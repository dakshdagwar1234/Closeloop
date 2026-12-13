import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import type {
  AuthUser,
  CaseDetail,
  PRDConflictRecord,
  PRDVersionRecord,
  TicketRecord,
} from "../types";
import {
  categoryBadgeClass,
  formatLabel,
  formatTimestamp,
  statusBadgeClass,
} from "../badges";

interface Props {
  user: AuthUser;
  onUnauthorized: () => void;
}

function renderReadableValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "string") return val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  if (Array.isArray(val)) {
    return val.map((item) => renderReadableValue(item)).join(", ");
  }
  if (typeof val === "object") {
    return Object.entries(val as Record<string, unknown>)
      .map(([k, v]) => `${formatLabel(k)}: ${renderReadableValue(v)}`)
      .join(" · ");
  }
  return String(val);
}

function formatDetailEntries(
  details: Record<string, unknown> | null | undefined
): Array<{ label: string; value: string }> {
  if (!details) return [];
  return Object.entries(details)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => ({
      label: formatLabel(k),
      value: renderReadableValue(v),
    }));
}

function PrdDiffPanel({ diff }: { diff: PRDVersionRecord["diff_from_previous"] }) {
  if (!diff || typeof diff !== "object") return null;
  if (diff.is_initial) {
    return (
      <div className="diff-box">
        <strong>Initial PRD Version</strong>
        <p className="small muted" style={{ margin: "4px 0 0" }}>
          First draft created from intake facts and conversation context.
        </p>
      </div>
    );
  }

  const changedFields = diff.changed_fields ?? [];
  const addedReqs = diff.added_requirements ?? [];
  const updatedReqs = diff.updated_requirements ?? [];
  const preservedIds = diff.preserved_agreed_ids ?? [];
  const addedQuestions = diff.open_questions_added ?? [];
  const resolvedQuestions = diff.open_questions_resolved ?? [];

  const hasAny =
    changedFields.length > 0 ||
    addedReqs.length > 0 ||
    updatedReqs.length > 0 ||
    preservedIds.length > 0 ||
    addedQuestions.length > 0 ||
    resolvedQuestions.length > 0;

  if (!hasAny) return null;

  return (
    <div className="diff-box">
      <strong style={{ display: "block", marginBottom: "8px" }}>
        Changes from Previous Version
      </strong>
      <div className="kv-chips">
        {changedFields.map((f) => (
          <span key={`cf-${f}`} className="kv-chip">
            <strong>Updated field:</strong> {formatLabel(f)}
          </span>
        ))}
        {addedReqs.map((r) => (
          <span key={`ar-${r}`} className="kv-chip">
            <strong>Added req:</strong> {r}
          </span>
        ))}
        {updatedReqs.map((r) => (
          <span key={`ur-${r}`} className="kv-chip">
            <strong>Revised req:</strong> {r}
          </span>
        ))}
        {preservedIds.map((r) => (
          <span key={`pr-${r}`} className="kv-chip">
            <strong>Preserved agreed:</strong> {r}
          </span>
        ))}
        {resolvedQuestions.map((q, i) => (
          <span key={`rq-${i}`} className="kv-chip">
            <strong>Resolved Q:</strong> {q}
          </span>
        ))}
        {addedQuestions.map((q, i) => (
          <span key={`aq-${i}`} className="kv-chip">
            <strong>New Q:</strong> {q}
          </span>
        ))}
      </div>
    </div>
  );
}

export function CaseDetailPage({ user, onUnauthorized }: Props) {
  const { id } = useParams<{ id: string }>();
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [followUpMsg, setFollowUpMsg] = useState("");
  const [sendingMsg, setSendingMsg] = useState(false);

  const [selectedPrdVersion, setSelectedPrdVersion] = useState<number | null>(null);
  const [prdContext, setPrdContext] = useState("");
  const [generatingPrd, setGeneratingPrd] = useState(false);

  const [stakeholderStatement, setStakeholderStatement] = useState("");
  const [stakeholderTopic, setStakeholderTopic] = useState("");
  const [submittingFeedback, setSubmittingFeedback] = useState(false);

  const [conflictOption, setConflictOption] = useState<Record<number, string>>({});
  const [conflictDecision, setConflictDecision] = useState<Record<number, string>>({});
  const [conflictReason, setConflictReason] = useState<Record<number, string>>({});
  const [resolvingConflictId, setResolvingConflictId] = useState<number | null>(null);

  const [approvalNotes, setApprovalNotes] = useState("");
  const [approvingPrd, setApprovingPrd] = useState(false);

  const [ticketDrafts, setTicketDrafts] = useState<
    Record<string, { status: string; blockerReason: string }>
  >({});
  const [updatingTicketId, setUpdatingTicketId] = useState<string | null>(null);

  const [confirmNotes, setConfirmNotes] = useState("");
  const [reopenReason, setReopenReason] = useState("");
  const [confirming, setConfirming] = useState(false);

  async function loadCase(preserveSelectedVersion = false) {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const data = await api.getCase(id);
      setDetail(data);
      if (data.prd_versions.length > 0) {
        const latest = data.prd_versions[data.prd_versions.length - 1].version_number;
        setSelectedPrdVersion((prev) =>
          preserveSelectedVersion &&
          prev !== null &&
          data.prd_versions.some((v) => v.version_number === prev)
            ? prev
            : latest
        );
      } else {
        setSelectedPrdVersion(null);
      }
      const drafts: Record<string, { status: string; blockerReason: string }> = {};
      for (const t of data.tickets) {
        drafts[t.id] = {
          status: t.status,
          blockerReason: t.blocker_reason || "",
        };
      }
      setTicketDrafts(drafts);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load case.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    setSelectedPrdVersion(null);
    setActionNotice(null);
    setActionError(null);
    setFollowUpMsg("");
    setPrdContext("");
    setStakeholderStatement("");
    setStakeholderTopic("");
    setApprovalNotes("");
    setConfirmNotes("");
    setReopenReason("");
    setConflictOption({});
    setConflictDecision({});
    setConflictReason({});
    void loadCase(false);
  }, [id]);

  const activePrd: PRDVersionRecord | null = useMemo(() => {
    if (!detail || detail.prd_versions.length === 0) return null;
    return (
      detail.prd_versions.find((p) => p.version_number === selectedPrdVersion) ||
      detail.prd_versions[detail.prd_versions.length - 1]
    );
  }, [detail, selectedPrdVersion]);

  const latestPrd: PRDVersionRecord | null = useMemo(() => {
    if (!detail || detail.prd_versions.length === 0) return null;
    return detail.prd_versions[detail.prd_versions.length - 1];
  }, [detail]);

  if (loading && !detail) {
    return (
      <div>
        <div style={{ marginBottom: "14px" }}>
          <Link to="/" className="small">
            &larr; Back to cases
          </Link>
        </div>
        <div className="alert alert-wake">
          Note: The server may take up to a minute to wake up on the first request.
        </div>
        <div className="card">
          <div className="loading-box">
            <span className="spinner" aria-hidden="true" />
            <span>Loading case details...</span>
          </div>
        </div>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div>
        <div style={{ marginBottom: "14px" }}>
          <Link to="/" className="small">
            &larr; Back to cases
          </Link>
        </div>
        <div className="alert alert-error">{error || "Case not found."}</div>
        <div className="alert alert-wake">
          Note: The backend server may take up to a minute to wake up on the first request.
        </div>
      </div>
    );
  }

  const isOwner = detail.owner_id === user.id;
  const isAdmin = user.role === "admin";
  const isStakeholder = user.role === "stakeholder" || isAdmin;
  const isEngineer = user.role === "engineer" || isAdmin;
  const canConfirmOrReopen = user.role === "requester" && isOwner;
  const category = detail.current_classification?.category || "";
  const isFeatureLike = category === "feature" || category === "enhancement";
  const openConflicts = detail.conflicts.filter((c) => c.status === "open");

  const hasClassificationSection = Boolean(
    detail.current_classification ||
      detail.duplicate_check?.is_duplicate ||
      detail.classification_history.length > 0
  );

  const hasEvidenceSection = Boolean(
    detail.resolution ||
      (detail.current_classification?.evidence &&
        detail.current_classification.evidence.length > 0) ||
      detail.duplicate_check?.is_duplicate
  );

  const hasPrdSection = Boolean(
    isFeatureLike ||
      detail.prd_versions.length > 0 ||
      detail.conflicts.length > 0 ||
      detail.approvals.length > 0
  );

  async function handleSendMessage(e: FormEvent) {
    e.preventDefault();
    if (!followUpMsg.trim() || !id) return;
    setSendingMsg(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const updated = await api.addMessage(id, followUpMsg.trim());
      setDetail(updated);
      setFollowUpMsg("");
      setActionNotice("Message processed and case updated.");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSendingMsg(false);
    }
  }

  async function handleGeneratePrd(e: FormEvent) {
    e.preventDefault();
    if (!id) return;
    setGeneratingPrd(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const prd = await api.generatePrd(id, prdContext.trim() || undefined);
      setPrdContext("");
      setSelectedPrdVersion(prd.version_number);
      await loadCase(true);
      setActionNotice(`Generated PRD v${prd.version_number}.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to generate PRD.");
    } finally {
      setGeneratingPrd(false);
    }
  }

  async function handleStakeholderFeedback(e: FormEvent) {
    e.preventDefault();
    if (!id || !stakeholderStatement.trim()) return;
    setSubmittingFeedback(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await api.submitStakeholderFeedback(
        id,
        stakeholderStatement.trim(),
        stakeholderTopic.trim() || undefined
      );
      setStakeholderStatement("");
      setStakeholderTopic("");
      await loadCase(false);
      setActionNotice("Stakeholder feedback recorded.");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(
        err instanceof Error ? err.message : "Failed to submit stakeholder feedback."
      );
    } finally {
      setSubmittingFeedback(false);
    }
  }

  async function handleResolveConflict(conflict: PRDConflictRecord) {
    if (!id) return;
    const defaultOpt = conflict.proposed_options?.[0]?.option || "";
    const opt = (conflictOption[conflict.id] ?? defaultOpt).trim();
    const dec = (conflictDecision[conflict.id] ?? "").trim();
    const reason = (conflictReason[conflict.id] ?? "").trim();
    if (!opt || !dec || !reason) {
      setActionError(
        "Please select an option, enter a decision summary, and provide a reason."
      );
      return;
    }
    setResolvingConflictId(conflict.id);
    setActionError(null);
    setActionNotice(null);
    try {
      await api.resolveConflict(id, conflict.id, opt, dec, reason);
      await loadCase(false);
      setActionNotice(`Conflict #${conflict.id} resolved.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to resolve conflict.");
    } finally {
      setResolvingConflictId(null);
    }
  }

  async function handleApprovePrd() {
    if (!id || !latestPrd) return;
    setApprovingPrd(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await api.approvePrd(id, latestPrd.version_number, approvalNotes.trim() || undefined);
      setApprovalNotes("");
      await loadCase(true);
      setActionNotice(
        `PRD v${latestPrd.version_number} approved and engineering tickets created.`
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to approve PRD.");
    } finally {
      setApprovingPrd(false);
    }
  }

  async function handleUpdateTicket(ticket: TicketRecord) {
    const draft = ticketDrafts[ticket.id];
    if (!draft) return;
    setUpdatingTicketId(ticket.id);
    setActionError(null);
    setActionNotice(null);
    try {
      await api.updateTicket(
        ticket.id,
        draft.status,
        draft.blockerReason.trim() || undefined
      );
      await loadCase(true);
      setActionNotice(`Ticket ${ticket.id} updated to "${formatLabel(draft.status)}".`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to update ticket.");
    } finally {
      setUpdatingTicketId(null);
    }
  }

  async function handleConfirm() {
    if (!id) return;
    setConfirming(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const updated = await api.confirmCase(id, confirmNotes.trim() || undefined);
      setDetail(updated);
      setConfirmNotes("");
      setActionNotice("Resolution confirmed.");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to confirm case.");
    } finally {
      setConfirming(false);
    }
  }

  async function handleReopen(e: FormEvent) {
    e.preventDefault();
    if (!id || !reopenReason.trim()) return;
    setConfirming(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const updated = await api.reopenCase(id, reopenReason.trim());
      setDetail(updated);
      setReopenReason("");
      setActionNotice("Case reopened.");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setActionError(err instanceof Error ? err.message : "Failed to reopen case.");
    } finally {
      setConfirming(false);
    }
  }

  return (
    <div>
      <div className="section-header" style={{ marginBottom: "14px" }}>
        <Link to="/" className="small">
          &larr; Back to cases
        </Link>
        <button
          type="button"
          className="secondary small"
          disabled={loading}
          onClick={() => void loadCase(true)}
        >
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      {actionNotice && <div className="alert alert-success">{actionNotice}</div>}
      {actionError && <div className="alert alert-error">{actionError}</div>}

      {/* 1. SUMMARY */}
      <section className="card">
        <div className="section-header" style={{ marginBottom: "10px" }}>
          <div>
            <h1 style={{ fontSize: "1.35rem", margin: 0 }}>{detail.title || detail.case_id}</h1>
            <div className="small muted" style={{ marginTop: "4px" }}>
              Case ID: <code>{detail.case_id}</code> · Owner:{" "}
              <code>{detail.owner_id || "—"}</code> · Updated{" "}
              {formatTimestamp(detail.updated_at)}
            </div>
          </div>
          <div className="flex-row">
            {detail.current_classification?.category && (
              <span className={categoryBadgeClass(detail.current_classification.category)}>
                {formatLabel(detail.current_classification.category)}
              </span>
            )}
            <span className={statusBadgeClass(detail.status)}>
              {formatLabel(detail.status)}
            </span>
          </div>
        </div>

        <div className="kv-chips">
          <span className="kv-chip">
            <strong>Turns:</strong> {detail.turn_count}
          </span>
          {detail.current_classification && (
            <span className="kv-chip">
              <strong>Confidence:</strong>{" "}
              {Math.round(detail.current_classification.confidence * 100)}%
            </span>
          )}
          <span className="kv-chip">
            <strong>Created:</strong> {formatTimestamp(detail.created_at)}
          </span>
        </div>

        {detail.known_facts.length > 0 && (
          <div style={{ marginTop: "14px" }}>
            <strong className="small">Known Facts</strong>
            <div className="kv-chips" style={{ marginTop: "6px" }}>
              {detail.known_facts.map((f, idx) => (
                <span key={idx} className="kv-chip">
                  <strong>{formatLabel(f.fact_key)}:</strong> {f.fact_value}
                </span>
              ))}
            </div>
          </div>
        )}

        {detail.unknown_items.length > 0 && (
          <div style={{ marginTop: "12px" }}>
            <strong className="small">User Marked Unknown</strong>
            <div className="kv-chips" style={{ marginTop: "6px" }}>
              {detail.unknown_items.map((u, idx) => (
                <span key={idx} className="kv-chip">
                  {formatLabel(u.fact_key)}
                </span>
              ))}
            </div>
          </div>
        )}

        {canConfirmOrReopen && (
          <>
            <div className="divider" />
            <div className="grid-2">
              <div>
                <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                  Confirm Resolution
                </strong>
                <div className="flex-row">
                  <input
                    type="text"
                    placeholder="Confirmation notes (optional)"
                    value={confirmNotes}
                    onChange={(e) => setConfirmNotes(e.target.value)}
                    disabled={confirming}
                    style={{ flex: 1 }}
                  />
                  <button
                    type="button"
                    className="success"
                    disabled={confirming || detail.status === "confirmed"}
                    onClick={handleConfirm}
                  >
                    {detail.status === "confirmed" ? "Confirmed" : "Confirm"}
                  </button>
                </div>
              </div>
              <form onSubmit={handleReopen}>
                <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                  Reopen Case
                </strong>
                <div className="flex-row">
                  <input
                    type="text"
                    placeholder="Reason for reopening (required)"
                    value={reopenReason}
                    onChange={(e) => setReopenReason(e.target.value)}
                    disabled={confirming}
                    style={{ flex: 1 }}
                  />
                  <button
                    type="submit"
                    className="danger"
                    disabled={confirming || !reopenReason.trim()}
                  >
                    Reopen
                  </button>
                </div>
              </form>
            </div>
          </>
        )}
      </section>

      {/* 2. CLASSIFICATION + REASON */}
      {hasClassificationSection && (
        <section className="card">
          <h3>Classification &amp; Reasoning</h3>

          {detail.current_classification && (
            <div className="evidence-item" style={{ marginBottom: "12px" }}>
              <div className="section-header" style={{ marginBottom: "8px" }}>
                <div className="flex-row">
                  <span
                    className={categoryBadgeClass(detail.current_classification.category)}
                  >
                    {formatLabel(detail.current_classification.category)}
                  </span>
                  <span className="small muted">
                    Confidence:{" "}
                    <strong>
                      {Math.round(detail.current_classification.confidence * 100)}%
                    </strong>
                  </span>
                </div>
                {detail.current_classification.created_at && (
                  <span className="small muted">
                    {formatTimestamp(detail.current_classification.created_at)}
                  </span>
                )}
              </div>
              <p style={{ margin: "0 0 8px", fontSize: "0.92rem" }}>
                {detail.current_classification.reasoning}
              </p>
              {detail.current_classification.what_would_change && (
                <div className="small muted">
                  <strong>What would change this decision:</strong>{" "}
                  {detail.current_classification.what_would_change}
                </div>
              )}
            </div>
          )}

          {detail.duplicate_check?.is_duplicate && (
            <div className="alert alert-info" style={{ marginBottom: "12px" }}>
              <strong>Duplicate Match:</strong>{" "}
              {detail.duplicate_check.matched_case_id ? (
                <Link to={`/cases/${detail.duplicate_check.matched_case_id}`}>
                  {detail.duplicate_check.matched_case_id}
                </Link>
              ) : (
                "Existing case"
              )}
              {detail.duplicate_check.reason && ` — ${detail.duplicate_check.reason}`}
            </div>
          )}

          {detail.classification_history.length > 1 && (
            <details>
              <summary className="small muted" style={{ cursor: "pointer" }}>
                Classification history ({detail.classification_history.length} revisions)
              </summary>
              <div className="evidence-list" style={{ marginTop: "8px" }}>
                {detail.classification_history.map((item, idx) => (
                  <div key={idx} className="evidence-item">
                    <div className="section-header" style={{ marginBottom: "4px" }}>
                      <span className={categoryBadgeClass(item.category)}>
                        {formatLabel(item.category)} ({Math.round(item.confidence * 100)}%)
                      </span>
                      <span className="small muted">{formatTimestamp(item.created_at)}</span>
                    </div>
                    <div className="small">{item.reasoning}</div>
                  </div>
                ))}
              </div>
            </details>
          )}
        </section>
      )}

      {/* 3. CHAT */}
      {(detail.messages.length > 0 || isOwner || isAdmin) && (
        <section className="card">
          <h3>Conversation</h3>

          {detail.questions.length > 0 && (
            <div className="alert alert-info">
              <strong>Open Questions</strong>
              <ul className="clean-list" style={{ marginTop: "6px" }}>
                {detail.questions.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ul>
            </div>
          )}

          {detail.missing_info.length > 0 && (
            <div className="kv-chips" style={{ marginBottom: "12px" }}>
              <span className="small muted" style={{ alignSelf: "center" }}>
                Still needed:
              </span>
              {detail.missing_info.map((m, idx) => (
                <span key={idx} className="badge badge-amber">
                  {formatLabel(m)}
                </span>
              ))}
            </div>
          )}

          {detail.messages.length === 0 ? (
            <div className="empty-state">No messages recorded yet.</div>
          ) : (
            <div className="chat-list">
              {detail.messages.map((m, idx) => (
                <div
                  key={m.id || idx}
                  className={`chat-bubble ${
                    m.role === "user"
                      ? "chat-user"
                      : m.role === "stakeholder"
                      ? "chat-stakeholder"
                      : "chat-assistant"
                  }`}
                >
                  <div className="section-header" style={{ marginBottom: "4px" }}>
                    <strong className="small" style={{ textTransform: "capitalize" }}>
                      {m.role} · Turn {m.turn_number}
                    </strong>
                    <span className="small muted">{formatTimestamp(m.created_at)}</span>
                  </div>
                  <div style={{ whiteSpace: "pre-wrap", fontSize: "0.92rem" }}>
                    {m.content}
                  </div>
                </div>
              ))}
            </div>
          )}

          {(isOwner || isAdmin) && (
            <form onSubmit={handleSendMessage} style={{ marginTop: "14px" }}>
              <div className="form-group">
                <label htmlFor="follow-up-msg">Send a follow-up message</label>
                <textarea
                  id="follow-up-msg"
                  rows={2}
                  value={followUpMsg}
                  onChange={(e) => setFollowUpMsg(e.target.value)}
                  placeholder="Answer open questions or add new details..."
                  disabled={sendingMsg}
                />
              </div>
              <button type="submit" disabled={sendingMsg || !followUpMsg.trim()}>
                {sendingMsg ? "Sending..." : "Send Message"}
              </button>
              {sendingMsg && (
                <div className="loading-box" style={{ marginTop: "10px" }}>
                  <span className="spinner" aria-hidden="true" />
                  <span>Analyzing your reply...</span>
                </div>
              )}
            </form>
          )}
        </section>
      )}

      {/* 4. EVIDENCE + PR LINK */}
      {hasEvidenceSection && (
        <section className="card">
          <h3>{detail.resolution ? "Evidence & Pull Request" : "Evidence"}</h3>

          {detail.resolution && (
            <div style={{ marginBottom: "14px" }}>
              <div className="section-header" style={{ marginBottom: "10px" }}>
                <div className="flex-row">
                  <span className={statusBadgeClass(detail.resolution.verdict)}>
                    {formatLabel(detail.resolution.verdict)}
                  </span>
                  <span className="small muted">
                    Retries: {detail.resolution.retry_count}
                  </span>
                </div>
                {detail.resolution.pr_url && (
                  <a
                    href={detail.resolution.pr_url}
                    target="_blank"
                    rel="noreferrer"
                    className="badge badge-blue"
                    style={{ textDecoration: "none", fontSize: "0.85rem", padding: "5px 12px" }}
                  >
                    Open PR {detail.resolution.pr_number ? `#${detail.resolution.pr_number}` : ""}{" "}
                    &rarr;
                  </a>
                )}
              </div>

              <div className="grid-2" style={{ marginBottom: "10px" }}>
                <div className="evidence-item">
                  <div className="evidence-meta">Expected Behaviour</div>
                  <div className="small">{detail.resolution.expected_behavior || "—"}</div>
                </div>
                <div className="evidence-item">
                  <div className="evidence-meta">Actual Behaviour</div>
                  <div className="small">{detail.resolution.actual_behavior || "—"}</div>
                </div>
              </div>

              <div className="evidence-item" style={{ marginBottom: "10px" }}>
                <div className="evidence-meta">Root Cause</div>
                <div style={{ fontSize: "0.92rem" }}>
                  {detail.resolution.root_cause || "—"}
                </div>
              </div>

              {(detail.resolution.pr_branch || detail.resolution.verification_test_output) && (
                <div className="kv-chips" style={{ marginBottom: "10px" }}>
                  {detail.resolution.pr_branch && (
                    <span className="kv-chip">
                      <strong>Branch:</strong> <code>{detail.resolution.pr_branch}</code>
                    </span>
                  )}
                  {detail.resolution.repro_test_path && (
                    <span className="kv-chip">
                      <strong>Repro Test:</strong>{" "}
                      <code>{detail.resolution.repro_test_path}</code>
                    </span>
                  )}
                </div>
              )}

              {detail.resolution.verification_test_output && (
                <div className="evidence-item" style={{ marginBottom: "10px" }}>
                  <div className="evidence-meta">Verification Test Output</div>
                  <div className="small" style={{ whiteSpace: "pre-wrap" }}>
                    {detail.resolution.verification_test_output}
                  </div>
                </div>
              )}

              {detail.resolution.cited_evidence.length > 0 && (
                <div>
                  <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                    Cited Code, Logs &amp; Database Evidence
                  </strong>
                  <div className="evidence-list">
                    {detail.resolution.cited_evidence.map((ev, i) => (
                      <div key={i} className="evidence-item">
                        <div className="evidence-meta">
                          <span>{formatLabel(ev.source)}</span>
                        </div>
                        <div className="small">{ev.detail}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {detail.resolution.hypotheses.length > 0 && (
                <details style={{ marginTop: "10px" }}>
                  <summary className="small muted" style={{ cursor: "pointer" }}>
                    Investigation hypotheses ({detail.resolution.hypotheses.length})
                  </summary>
                  <ul className="clean-list small" style={{ marginTop: "6px" }}>
                    {detail.resolution.hypotheses.map((h, i) => (
                      <li key={i}>{h}</li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          )}

          {detail.current_classification &&
            detail.current_classification.evidence.length > 0 && (
              <div>
                <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                  Classification Evidence
                </strong>
                <div className="evidence-list">
                  {detail.current_classification.evidence.map((ev, idx) => (
                    <div key={idx} className="evidence-item">
                      <div className="small">{ev}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}
        </section>
      )}

      {/* 5. PRD / CONFLICTS */}
      {hasPrdSection && (
        <section className="card">
          <h3>Product Requirements &amp; Stakeholder Conflicts</h3>

          {detail.prd_versions.length === 0 ? (
            <div className="empty-state" style={{ marginBottom: "14px" }}>
              No PRD drafted yet for this feature or enhancement.
            </div>
          ) : (
            <div>
              <div className="tabs">
                {detail.prd_versions.map((v) => (
                  <button
                    key={v.version_number}
                    type="button"
                    className={`tab-btn ${
                      activePrd?.version_number === v.version_number ? "active" : ""
                    }`}
                    onClick={() => setSelectedPrdVersion(v.version_number)}
                  >
                    v{v.version_number} ({formatLabel(v.status)})
                  </button>
                ))}
              </div>

              {activePrd && (
                <div>
                  <div className="section-header" style={{ marginBottom: "10px" }}>
                    <span className={statusBadgeClass(activePrd.status)}>
                      {formatLabel(activePrd.status)}
                    </span>
                    <span className="small muted">
                      Created by {activePrd.created_by || "system"} ·{" "}
                      {formatTimestamp(activePrd.created_at)}
                    </span>
                  </div>

                  <div className="grid-2" style={{ marginBottom: "12px" }}>
                    <div className="evidence-item">
                      <div className="evidence-meta">Problem Statement</div>
                      <div className="small">{activePrd.content.problem || "TBD"}</div>
                    </div>
                    <div className="evidence-item">
                      <div className="evidence-meta">Target Users</div>
                      <div className="small">{activePrd.content.users || "TBD"}</div>
                    </div>
                    <div className="evidence-item">
                      <div className="evidence-meta">Current Process</div>
                      <div className="small">
                        {activePrd.content.current_process || "TBD"}
                      </div>
                    </div>
                    <div className="evidence-item">
                      <div className="evidence-meta">Baseline</div>
                      <div className="small">{activePrd.content.baseline || "TBD"}</div>
                    </div>
                    <div className="evidence-item">
                      <div className="evidence-meta">In Scope</div>
                      {activePrd.content.scope.length > 0 ? (
                        <ul className="clean-list small">
                          {activePrd.content.scope.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <div className="small">TBD</div>
                      )}
                    </div>
                    <div className="evidence-item">
                      <div className="evidence-meta">Out of Scope</div>
                      {activePrd.content.out_of_scope.length > 0 ? (
                        <ul className="clean-list small">
                          {activePrd.content.out_of_scope.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <div className="small">TBD</div>
                      )}
                    </div>
                  </div>

                  {activePrd.content.requirements.length > 0 && (
                    <div style={{ marginBottom: "12px" }}>
                      <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                        Requirements ({activePrd.content.requirements.length})
                      </strong>
                      <div className="table-wrap">
                        <table>
                          <thead>
                            <tr>
                              <th>ID</th>
                              <th>Requirement</th>
                              <th>Source</th>
                              <th>Priority</th>
                              <th>Status</th>
                            </tr>
                          </thead>
                          <tbody>
                            {activePrd.content.requirements.map((r) => (
                              <tr key={r.id}>
                                <td>
                                  <code>{r.id}</code>
                                </td>
                                <td className="small">{r.text}</td>
                                <td className="small muted">{r.source}</td>
                                <td className="small">{r.priority}</td>
                                <td>
                                  <span className={statusBadgeClass(r.status)}>
                                    {formatLabel(r.status)}
                                  </span>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}

                  <div className="grid-2" style={{ marginBottom: "12px" }}>
                    {activePrd.content.acceptance_criteria.length > 0 && (
                      <div className="evidence-item">
                        <div className="evidence-meta">Acceptance Criteria</div>
                        <ul className="clean-list small">
                          {activePrd.content.acceptance_criteria.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {activePrd.content.metrics.length > 0 && (
                      <div className="evidence-item">
                        <div className="evidence-meta">Success Metrics</div>
                        <ul className="clean-list small">
                          {activePrd.content.metrics.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {activePrd.content.edge_cases.length > 0 && (
                      <div className="evidence-item">
                        <div className="evidence-meta">Edge Cases</div>
                        <ul className="clean-list small">
                          {activePrd.content.edge_cases.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {activePrd.content.open_questions.length > 0 && (
                      <div className="evidence-item">
                        <div className="evidence-meta">Open Questions</div>
                        <ul className="clean-list small">
                          {activePrd.content.open_questions.map((item, i) => (
                            <li key={i}>{item}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>

                  {activePrd.alternatives.length > 0 && (
                    <div className="evidence-item" style={{ marginBottom: "12px" }}>
                      <div className="evidence-meta">Considered Alternatives</div>
                      <ul className="clean-list small">
                        {activePrd.alternatives.map((alt, i) => (
                          <li key={i}>
                            <strong>{alt.option}</strong> — Pros: {alt.pros} | Cons:{" "}
                            {alt.cons}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <PrdDiffPanel diff={activePrd.diff_from_previous} />
                </div>
              )}
            </div>
          )}

          {detail.approvals.length > 0 && (
            <div style={{ marginTop: "14px" }}>
              <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                Approvals
              </strong>
              <div className="evidence-list">
                {detail.approvals.map((ap) => (
                  <div key={ap.id} className="evidence-item">
                    <div className="section-header" style={{ marginBottom: "4px" }}>
                      <span className="badge badge-green">
                        v{ap.version_number} approved by {ap.approved_by}
                      </span>
                      <span className="small muted">{formatTimestamp(ap.created_at)}</span>
                    </div>
                    {ap.notes && <div className="small">{ap.notes}</div>}
                  </div>
                ))}
              </div>
            </div>
          )}

          {detail.conflicts.length > 0 && (
            <div style={{ marginTop: "16px" }}>
              <strong className="small" style={{ display: "block", marginBottom: "8px" }}>
                Stakeholder Conflicts ({detail.conflicts.length})
              </strong>
              <div className="evidence-list">
                {detail.conflicts.map((c) => {
                  const selectedOpt =
                    conflictOption[c.id] ?? c.proposed_options?.[0]?.option ?? "";
                  return (
                    <div key={c.id} className="evidence-item">
                      <div className="section-header" style={{ marginBottom: "8px" }}>
                        <strong>
                          #{c.id}: {c.topic}
                        </strong>
                        <span className={statusBadgeClass(c.status)}>
                          {formatLabel(c.status)}
                        </span>
                      </div>
                      <ul className="clean-list small" style={{ marginBottom: "8px" }}>
                        <li>
                          <strong>{c.position_a_author_name}:</strong> {c.position_a_text}
                        </li>
                        <li>
                          <strong>{c.position_b_author_name}:</strong> {c.position_b_text}
                        </li>
                      </ul>
                      {c.proposed_options.length > 0 && (
                        <div className="small muted" style={{ marginBottom: "8px" }}>
                          <strong>Proposed options:</strong>{" "}
                          {c.proposed_options
                            .map((o) => `${o.option} (${o.impact})`)
                            .join(" | ")}
                        </div>
                      )}
                      {c.status === "resolved" ? (
                        <div className="alert alert-success" style={{ marginBottom: 0 }}>
                          <strong>Decision ({c.chosen_option}):</strong> {c.decision}
                          {c.decision_reason && ` — ${c.decision_reason}`}
                          {c.decided_by && ` (by ${c.decided_by})`}
                        </div>
                      ) : (
                        isStakeholder && (
                          <div
                            style={{
                              marginTop: "10px",
                              paddingTop: "10px",
                              borderTop: "1px solid var(--border)",
                            }}
                          >
                            <div className="grid-2">
                              <div className="form-group">
                                <label htmlFor={`opt-${c.id}`}>Chosen Option</label>
                                {c.proposed_options.length > 0 ? (
                                  <select
                                    id={`opt-${c.id}`}
                                    value={selectedOpt}
                                    onChange={(e) =>
                                      setConflictOption((prev) => ({
                                        ...prev,
                                        [c.id]: e.target.value,
                                      }))
                                    }
                                  >
                                    {c.proposed_options.map((o) => (
                                      <option key={o.option} value={o.option}>
                                        {o.option}
                                      </option>
                                    ))}
                                  </select>
                                ) : (
                                  <input
                                    id={`opt-${c.id}`}
                                    type="text"
                                    value={selectedOpt}
                                    onChange={(e) =>
                                      setConflictOption((prev) => ({
                                        ...prev,
                                        [c.id]: e.target.value,
                                      }))
                                    }
                                    placeholder="Option name"
                                  />
                                )}
                              </div>
                              <div className="form-group">
                                <label htmlFor={`dec-${c.id}`}>Decision Summary</label>
                                <input
                                  id={`dec-${c.id}`}
                                  type="text"
                                  value={conflictDecision[c.id] ?? ""}
                                  onChange={(e) =>
                                    setConflictDecision((prev) => ({
                                      ...prev,
                                      [c.id]: e.target.value,
                                    }))
                                  }
                                  placeholder="Final agreed requirement"
                                />
                              </div>
                            </div>
                            <div className="form-group">
                              <label htmlFor={`rsn-${c.id}`}>Decision Reason</label>
                              <input
                                id={`rsn-${c.id}`}
                                type="text"
                                value={conflictReason[c.id] ?? ""}
                                onChange={(e) =>
                                  setConflictReason((prev) => ({
                                    ...prev,
                                    [c.id]: e.target.value,
                                  }))
                                }
                                placeholder="Why this option was chosen"
                              />
                            </div>
                            <button
                              type="button"
                              disabled={resolvingConflictId === c.id}
                              onClick={() => void handleResolveConflict(c)}
                            >
                              {resolvingConflictId === c.id
                                ? "Resolving..."
                                : "Resolve Conflict"}
                            </button>
                          </div>
                        )
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {(isOwner || isStakeholder) && (
            <>
              <div className="divider" />
              <div className="grid-2">
                <form onSubmit={handleGeneratePrd}>
                  <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                    {detail.prd_versions.length > 0
                      ? "Generate Next PRD Version"
                      : "Generate PRD"}
                  </strong>
                  <div className="form-group">
                    <input
                      type="text"
                      value={prdContext}
                      onChange={(e) => setPrdContext(e.target.value)}
                      placeholder="Additional context for the PRD (optional)"
                      disabled={generatingPrd}
                    />
                  </div>
                  <button type="submit" disabled={generatingPrd}>
                    {generatingPrd ? "Generating PRD..." : "Generate PRD"}
                  </button>
                </form>

                {isStakeholder && (
                  <form onSubmit={handleStakeholderFeedback}>
                    <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                      Add Stakeholder Requirement / Feedback
                    </strong>
                    <div className="form-group">
                      <input
                        type="text"
                        value={stakeholderTopic}
                        onChange={(e) => setStakeholderTopic(e.target.value)}
                        placeholder="Topic (optional, e.g. timeline)"
                        disabled={submittingFeedback}
                      />
                    </div>
                    <div className="form-group">
                      <input
                        type="text"
                        value={stakeholderStatement}
                        onChange={(e) => setStakeholderStatement(e.target.value)}
                        placeholder="Stakeholder requirement or constraint"
                        disabled={submittingFeedback}
                        required
                      />
                    </div>
                    <button
                      type="submit"
                      className="secondary"
                      disabled={submittingFeedback || !stakeholderStatement.trim()}
                    >
                      {submittingFeedback ? "Submitting..." : "Submit Stakeholder Input"}
                    </button>
                  </form>
                )}
              </div>

              {isStakeholder && latestPrd && latestPrd.status !== "approved" && (
                <div
                  style={{
                    marginTop: "14px",
                    paddingTop: "14px",
                    borderTop: "1px solid var(--border)",
                  }}
                >
                  <strong className="small" style={{ display: "block", marginBottom: "6px" }}>
                    Stakeholder Approval (v{latestPrd.version_number})
                  </strong>
                  {openConflicts.length > 0 && (
                    <div className="alert alert-error">
                      Resolve all {openConflicts.length} open conflict(s) before approving
                      this PRD.
                    </div>
                  )}
                  <div className="flex-row">
                    <input
                      type="text"
                      value={approvalNotes}
                      onChange={(e) => setApprovalNotes(e.target.value)}
                      placeholder="Approval notes (optional)"
                      disabled={approvingPrd || openConflicts.length > 0}
                      style={{ flex: 1 }}
                    />
                    <button
                      type="button"
                      className="success"
                      disabled={approvingPrd || openConflicts.length > 0}
                      onClick={() => void handleApprovePrd()}
                    >
                      {approvingPrd
                        ? "Approving..."
                        : `Approve PRD v${latestPrd.version_number}`}
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      )}

      {/* 6. TICKETS */}
      {detail.tickets.length > 0 && (
        <section className="card">
          <h3>Engineering Tickets ({detail.tickets.length})</h3>
          <div className="evidence-list">
            {detail.tickets.map((t) => {
              const draft = ticketDrafts[t.id] || {
                status: t.status,
                blockerReason: t.blocker_reason || "",
              };
              return (
                <div key={t.id} className="evidence-item">
                  <div className="section-header" style={{ marginBottom: "6px" }}>
                    <div>
                      <code>{t.id}</code>{" "}
                      <strong style={{ marginLeft: "6px" }}>{t.title}</strong>
                    </div>
                    <span className={statusBadgeClass(t.status)}>
                      {formatLabel(t.status)}
                    </span>
                  </div>
                  <div className="small" style={{ marginBottom: "8px" }}>
                    {t.description}
                  </div>
                  <div className="kv-chips" style={{ marginBottom: isEngineer ? "10px" : 0 }}>
                    {t.assigned_to && (
                      <span className="kv-chip">
                        <strong>Assigned:</strong> {t.assigned_to}
                      </span>
                    )}
                    {t.requirement_ids.map((reqId) => (
                      <span key={reqId} className="kv-chip">
                        <code>{reqId}</code>
                      </span>
                    ))}
                    {t.blocker_reason && (
                      <span className="badge badge-red">
                        Blocker: {t.blocker_reason}
                      </span>
                    )}
                  </div>
                  {isEngineer && (
                    <div
                      className="flex-row"
                      style={{
                        marginTop: "8px",
                        paddingTop: "8px",
                        borderTop: "1px solid var(--border)",
                      }}
                    >
                      <select
                        value={draft.status}
                        onChange={(e) =>
                          setTicketDrafts((prev) => ({
                            ...prev,
                            [t.id]: { ...draft, status: e.target.value },
                          }))
                        }
                        style={{ width: "auto", minWidth: "145px" }}
                      >
                        <option value="todo">todo</option>
                        <option value="in_progress">in_progress</option>
                        <option value="blocked">blocked</option>
                        <option value="done">done</option>
                      </select>
                      <input
                        type="text"
                        placeholder="Blocker reason (if blocked)"
                        value={draft.blockerReason}
                        onChange={(e) =>
                          setTicketDrafts((prev) => ({
                            ...prev,
                            [t.id]: { ...draft, blockerReason: e.target.value },
                          }))
                        }
                        style={{ flex: 1 }}
                      />
                      <button
                        type="button"
                        disabled={updatingTicketId === t.id}
                        onClick={() => void handleUpdateTicket(t)}
                      >
                        {updatingTicketId === t.id ? "Saving..." : "Update Ticket"}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* 7. AUDIT TIMELINE */}
      {detail.audit_log.length > 0 && (
        <section className="card">
          <h3>Audit Timeline ({detail.audit_log.length})</h3>
          <ul className="timeline">
            {detail.audit_log.map((a, idx) => {
              const evtLower = (a.event_type || "").toLowerCase();
              const dotClass =
                evtLower.includes("fail") ||
                evtLower.includes("error") ||
                evtLower.includes("conflict") ||
                evtLower.includes("reopen")
                  ? "timeline-dot timeline-dot-red"
                  : evtLower.includes("approv") ||
                    evtLower.includes("confirm") ||
                    evtLower.includes("resolv") ||
                    evtLower.includes("pr_")
                  ? "timeline-dot timeline-dot-green"
                  : "timeline-dot";
              const detailEntries = formatDetailEntries(a.details);
              return (
                <li key={a.id || idx} className="timeline-item">
                  <span className={dotClass} aria-hidden="true" />
                  <div className="timeline-card">
                    <div className="section-header" style={{ marginBottom: "6px" }}>
                      <div className="flex-row">
                        <strong style={{ fontSize: "0.9rem" }}>
                          {formatLabel(a.event_type)}
                        </strong>
                        {a.actor && (
                          <span className="badge badge-slate">{a.actor}</span>
                        )}
                      </div>
                      <span className="small muted">{formatTimestamp(a.created_at)}</span>
                    </div>

                    {(a.model_used ||
                      (a.total_tokens !== null && a.total_tokens > 0) ||
                      (a.latency_ms !== null && a.latency_ms > 0) ||
                      detailEntries.length > 0) && (
                      <div className="kv-chips">
                        {a.model_used && (
                          <span className="kv-chip">
                            <strong>Model:</strong> {a.model_used}
                          </span>
                        )}
                        {a.total_tokens !== null && a.total_tokens > 0 && (
                          <span className="kv-chip">
                            <strong>Tokens:</strong> {a.total_tokens}
                          </span>
                        )}
                        {a.latency_ms !== null && a.latency_ms > 0 && (
                          <span className="kv-chip">
                            <strong>Latency:</strong> {a.latency_ms} ms
                          </span>
                        )}
                        {detailEntries.map((entry, eIdx) => (
                          <span key={eIdx} className="kv-chip">
                            <strong>{entry.label}:</strong> {entry.value}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
