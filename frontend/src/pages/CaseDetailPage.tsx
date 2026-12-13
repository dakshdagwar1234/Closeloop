import { FormEvent, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import type { AuthUser, CaseDetail } from "../types";

interface Props {
  user: AuthUser;
  onUnauthorized: () => void;
}

export function CaseDetailPage({ user, onUnauthorized }: Props) {
  const { id } = useParams<{ id: string }>();
  const [data, setData] = useState<CaseDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);

  const [reply, setReply] = useState("");
  const [prdContext, setPrdContext] = useState("");
  const [selectedPrdVersion, setSelectedPrdVersion] = useState<number | null>(null);
  const [fbTopic, setFbTopic] = useState("");
  const [fbStatement, setFbStatement] = useState("");
  const [approveNotes, setApproveNotes] = useState("");
  const [reopenReason, setReopenReason] = useState("");
  const [confirmNotes, setConfirmNotes] = useState("");

  // Per-conflict resolution inputs
  const [conflictOption, setConflictOption] = useState<Record<number, string>>({});
  const [conflictDecision, setConflictDecision] = useState<Record<number, string>>({});
  const [conflictReason, setConflictReason] = useState<Record<number, string>>({});

  // Per-ticket update inputs
  const [ticketStatus, setTicketStatus] = useState<Record<string, string>>({});
  const [ticketBlocker, setTicketBlocker] = useState<Record<string, string>>({});

  async function loadCase() {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const detail = await api.getCase(id);
      setData(detail);
      if (detail.prd_versions.length > 0) {
        const latest = detail.prd_versions[detail.prd_versions.length - 1].version_number;
        setSelectedPrdVersion((prev) => prev ?? latest);
      }
      const nextStatus: Record<string, string> = {};
      const nextBlocker: Record<string, string> = {};
      for (const t of detail.tickets) {
        nextStatus[t.id] = t.status;
        nextBlocker[t.id] = t.blocker_reason || "";
      }
      setTicketStatus(nextStatus);
      setTicketBlocker(nextBlocker);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof ApiError ? err.message : "Failed to load case");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadCase();
  }, [id]);

  async function runAction(label: string, fn: () => Promise<void>) {
    setBusyAction(label);
    setError(null);
    setInfoMsg(null);
    try {
      await fn();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof ApiError ? err.message : `${label} failed`);
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSendMessage(e: FormEvent) {
    e.preventDefault();
    if (!id || !reply.trim()) return;
    await runAction("Sending message", async () => {
      const updated = await api.addMessage(id, reply.trim());
      setData(updated);
      setReply("");
    });
  }

  async function handleGeneratePrd(e: FormEvent) {
    e.preventDefault();
    if (!id) return;
    await runAction("Generating PRD", async () => {
      const created = await api.generatePrd(id, prdContext);
      setPrdContext("");
      setSelectedPrdVersion(created.version_number);
      setInfoMsg(`Created PRD v${created.version_number}`);
      await loadCase();
    });
  }

  async function handleStakeholderFeedback(e: FormEvent) {
    e.preventDefault();
    if (!id || !fbStatement.trim()) return;
    await runAction("Submitting feedback", async () => {
      const res = await api.submitStakeholderFeedback(id, fbStatement.trim(), fbTopic);
      setFbStatement("");
      setFbTopic("");
      setInfoMsg(
        res.conflict_detected
          ? "Stakeholder contradiction recorded — approval is blocked until resolved."
          : `Stakeholder feedback incorporated into PRD v${res.prd_version.version_number}.`
      );
      setSelectedPrdVersion(res.prd_version.version_number);
      await loadCase();
    });
  }

  async function handleResolveConflict(conflictId: number) {
    if (!id) return;
    const opt = conflictOption[conflictId] || "";
    const dec = conflictDecision[conflictId] || "";
    const rsn = conflictReason[conflictId] || "";
    await runAction("Resolving conflict", async () => {
      const res = await api.resolveConflict(id, conflictId, opt, dec, rsn);
      setSelectedPrdVersion(res.prd_version.version_number);
      setInfoMsg(`Conflict #${conflictId} resolved; PRD v${res.prd_version.version_number} drafted.`);
      await loadCase();
    });
  }

  async function handleApprovePrd(versionNumber: number) {
    if (!id) return;
    await runAction("Approving PRD", async () => {
      const res = await api.approvePrd(id, versionNumber, approveNotes);
      setApproveNotes("");
      setInfoMsg(
        res.idempotent_replay
          ? `PRD v${versionNumber} was already approved (${res.tickets.length} existing ticket(s)).`
          : `Approved PRD v${versionNumber}; created ${res.tickets.length} requirement-linked ticket(s).`
      );
      await loadCase();
    });
  }

  async function handleUpdateTicket(ticketId: string) {
    await runAction(`Updating ${ticketId}`, async () => {
      await api.updateTicket(
        ticketId,
        ticketStatus[ticketId] || "in_progress",
        ticketBlocker[ticketId]
      );
      setInfoMsg(`Updated ticket ${ticketId}`);
      await loadCase();
    });
  }

  async function handleConfirm() {
    if (!id) return;
    await runAction("Confirming resolution", async () => {
      const updated = await api.confirmCase(id, confirmNotes);
      setData(updated);
      setConfirmNotes("");
      setInfoMsg("Case confirmed.");
    });
  }

  async function handleReopen(e: FormEvent) {
    e.preventDefault();
    if (!id || !reopenReason.trim()) return;
    await runAction("Reopening case", async () => {
      const updated = await api.reopenCase(id, reopenReason.trim());
      setData(updated);
      setReopenReason("");
      setInfoMsg("Case reopened.");
    });
  }

  if (loading && !data) {
    return (
      <div className="container">
        <p className="muted">Loading case...</p>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="container">
        {error && <div className="alert-error">{error}</div>}
        <Link to="/">← Back to cases</Link>
      </div>
    );
  }

  const cls = data.current_classification;
  const isOwnerRequester = user.role === "requester" && data.owner_id === user.id;
  const isStakeholder = user.role === "stakeholder";
  const isStakeholderOrAdmin = user.role === "stakeholder" || user.role === "admin";
  const isEngineerOrAdmin = user.role === "engineer" || user.role === "admin";
  const openConflicts = data.conflicts.filter((c) => c.status === "open");
  const activePrd =
    data.prd_versions.find((p) => p.version_number === selectedPrdVersion) ||
    data.prd_versions[data.prd_versions.length - 1] ||
    null;
  const isFeatureOrEnhancement =
    cls?.category === "feature" || cls?.category === "enhancement";

  return (
    <div className="container">
      <div className="space-between" style={{ marginBottom: "0.75rem" }}>
        <Link to="/">← Back to cases</Link>
        <button type="button" className="secondary" onClick={() => void loadCase()} disabled={!!busyAction}>
          Refresh
        </button>
      </div>

      {busyAction && <div className="alert-info">{busyAction}...</div>}
      {error && <div className="alert-error">{error}</div>}
      {infoMsg && <div className="alert-info">{infoMsg}</div>}

      {/* Summary & Classification */}
      <div className="card">
        <div className="space-between">
          <div>
            <h2 style={{ marginBottom: "0.25rem" }}>{data.title}</h2>
            <div className="muted">
              Case ID: <code>{data.case_id}</code> · Turns: {data.turn_count}/5
            </div>
          </div>
          <div className="row">
            <span className="badge badge-blue">{data.status}</span>
            {cls && (
              <span className="badge badge-amber">
                {cls.category} ({Math.round(cls.confidence * 100)}%)
              </span>
            )}
          </div>
        </div>

        {cls && (
          <div style={{ marginTop: "0.85rem" }}>
            <div><strong>Reason:</strong> {cls.reasoning}</div>
            <div className="muted" style={{ marginTop: "0.25rem" }}>
              <strong>What would change:</strong> {cls.what_would_change}
            </div>
            {cls.duplicate_of_case_id && (
              <div style={{ marginTop: "0.25rem" }}>
                <strong>Duplicate of:</strong>{" "}
                <Link to={`/cases/${cls.duplicate_of_case_id}`}>{cls.duplicate_of_case_id}</Link>
              </div>
            )}
            <div style={{ marginTop: "0.45rem" }}>
              <strong>Evidence:</strong>
              <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
                {cls.evidence.map((ev, idx) => (
                  <li key={idx}>{ev}</li>
                ))}
              </ul>
            </div>
          </div>
        )}
      </div>

      {/* Requester Confirm / Reopen (for both PRD and bug cases) */}
      {isOwnerRequester && (
        <div className="card">
          <h3>Requester Confirmation</h3>
          <div className="grid-2">
            <div>
              <label htmlFor="confirm-notes">Confirm Notes (optional)</label>
              <input
                id="confirm-notes"
                type="text"
                value={confirmNotes}
                onChange={(e) => setConfirmNotes(e.target.value)}
                placeholder="Verified working as expected"
              />
              <button
                type="button"
                className="success"
                style={{ marginTop: "0.5rem" }}
                disabled={!!busyAction}
                onClick={() => void handleConfirm()}
              >
                Confirm Solution
              </button>
            </div>
            <form onSubmit={handleReopen}>
              <label htmlFor="reopen-reason">Reopen Reason</label>
              <input
                id="reopen-reason"
                type="text"
                value={reopenReason}
                onChange={(e) => setReopenReason(e.target.value)}
                required
                placeholder="Explain what is still missing or broken..."
              />
              <button
                type="submit"
                className="danger"
                style={{ marginTop: "0.5rem" }}
                disabled={!!busyAction}
              >
                Reopen Case
              </button>
            </form>
          </div>
        </div>
      )}

      {/* Investigation & PR Resolution */}
      {data.resolution && (
        <div className="card">
          <div className="space-between">
            <h3>Investigation &amp; Resolution</h3>
            <span className="badge badge-green">{data.resolution.verdict}</span>
          </div>
          <p><strong>Expected:</strong> {data.resolution.expected_behavior}</p>
          <p><strong>Actual:</strong> {data.resolution.actual_behavior}</p>
          <p><strong>Root Cause:</strong> {data.resolution.root_cause}</p>
          {data.resolution.pr_url && (
            <p>
              <strong>Pull Request:</strong>{" "}
              <a href={data.resolution.pr_url} target="_blank" rel="noreferrer">
                {data.resolution.pr_url}
              </a>{" "}
              (branch <code>{data.resolution.pr_branch}</code>)
            </p>
          )}
          <div className="muted">
            Retries: {data.resolution.retry_count} · Demo failure flag:{" "}
            {data.resolution.demo_wrong_first_patch ? "ON" : "OFF"}
          </div>
          {data.resolution.cited_evidence.length > 0 && (
            <div style={{ marginTop: "0.5rem" }}>
              <strong>Cited Investigation Evidence:</strong>
              <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
                {data.resolution.cited_evidence.map((ev, i) => (
                  <li key={i}>
                    <code>{ev.source}</code>: {ev.detail}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Chat & Intake Conversation */}
      <div className="card">
        <h3>Conversation &amp; Facts</h3>
        <div className="grid-2" style={{ marginBottom: "0.75rem" }}>
          <div>
            <strong>Known Facts</strong>
            {data.known_facts.length === 0 ? (
              <p className="muted">None extracted yet.</p>
            ) : (
              <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
                {data.known_facts.map((f) => (
                  <li key={f.fact_key}>
                    <code>{f.fact_key}</code>: {f.fact_value}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <strong>Declined / Unknown (&quot;I don&apos;t know&quot;)</strong>
            {data.unknown_items.length === 0 ? (
              <p className="muted">None.</p>
            ) : (
              <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
                {data.unknown_items.map((f) => (
                  <li key={f.fact_key}>
                    <code>{f.fact_key}</code>: {f.fact_value}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        {data.messages.map((m) => (
          <div key={m.id} className={`msg ${m.role === "user" ? "msg-user" : "msg-assistant"}`}>
            <div className="muted" style={{ fontSize: "0.78rem" }}>
              {m.role.toUpperCase()} · Turn {m.turn_number}
            </div>
            <div>{m.content}</div>
          </div>
        ))}

        {data.questions.length > 0 && (
          <div className="alert-info">
            <strong>Questions:</strong>
            <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
              {data.questions.map((q, idx) => (
                <li key={idx}>{q}</li>
              ))}
            </ul>
          </div>
        )}

        {(isOwnerRequester || isEngineerOrAdmin) && data.turn_count < 5 && (
          <form onSubmit={handleSendMessage} style={{ marginTop: "0.75rem" }}>
            <label htmlFor="chat-reply">Follow-up Message</label>
            <textarea
              id="chat-reply"
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              placeholder="Reply to questions or share new information..."
              required
            />
            <button type="submit" style={{ marginTop: "0.5rem" }} disabled={!!busyAction}>
              Send Message
            </button>
          </form>
        )}
      </div>

      {/* PRD Versions, Diffs, Conflicts, Approval */}
      {(isFeatureOrEnhancement || data.prd_versions.length > 0) && (
        <div className="card">
          <div className="space-between">
            <h3>Product Requirements (PRD)</h3>
            {data.approvals.length > 0 && (
              <span className="badge badge-green">
                Approved v{data.approvals[data.approvals.length - 1].version_number}
              </span>
            )}
          </div>

          <form onSubmit={handleGeneratePrd} style={{ marginBottom: "1rem" }}>
            <label htmlFor="prd-ctx">New Info / Context for PRD Draft or Version Update</label>
            <div className="row">
              <input
                id="prd-ctx"
                type="text"
                value={prdContext}
                onChange={(e) => setPrdContext(e.target.value)}
                placeholder="Optional new requirements, users, baseline, or answers..."
                style={{ flex: 1 }}
              />
              <button type="submit" disabled={!!busyAction}>
                {data.prd_versions.length === 0 ? "Generate PRD v1" : "Create New PRD Version"}
              </button>
            </div>
          </form>

          {data.prd_versions.length > 0 && activePrd && (
            <>
              <div className="tabs">
                {data.prd_versions.map((v) => (
                  <button
                    key={v.id}
                    type="button"
                    className={`tab-btn ${v.version_number === activePrd.version_number ? "active" : ""}`}
                    onClick={() => setSelectedPrdVersion(v.version_number)}
                  >
                    v{v.version_number} ({v.status})
                  </button>
                ))}
              </div>

              {activePrd.discovery_questions.length > 0 && (
                <div className="alert-info">
                  <strong>Discovery Questions (Problem / Users / Process / Baseline):</strong>
                  <ul style={{ margin: "0.25rem 0", paddingLeft: "1.2rem" }}>
                    {activePrd.discovery_questions.map((q, i) => (
                      <li key={i}>{q}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="grid-2">
                <div>
                  <p><strong>Problem:</strong> {activePrd.content.problem}</p>
                  <p><strong>Users:</strong> {activePrd.content.users}</p>
                  <p><strong>Current Process:</strong> {activePrd.content.current_process}</p>
                  <p><strong>Baseline:</strong> {activePrd.content.baseline}</p>
                </div>
                <div>
                  <p><strong>Diff from Previous:</strong></p>
                  <pre>{JSON.stringify(activePrd.diff_from_previous, null, 2)}</pre>
                </div>
              </div>

              <h4>Requirements</h4>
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
                      <td><code>{r.id}</code></td>
                      <td>{r.text}</td>
                      <td>{r.source}</td>
                      <td>{r.priority}</td>
                      <td><span className="badge">{r.status}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="grid-2" style={{ marginTop: "0.85rem" }}>
                <div>
                  <strong>Scope</strong>
                  <ul>{activePrd.content.scope.map((s, i) => <li key={i}>{s}</li>)}</ul>
                  <strong>Out of Scope</strong>
                  <ul>{activePrd.content.out_of_scope.map((s, i) => <li key={i}>{s}</li>)}</ul>
                  <strong>Edge Cases</strong>
                  <ul>{activePrd.content.edge_cases.map((s, i) => <li key={i}>{s}</li>)}</ul>
                </div>
                <div>
                  <strong>Acceptance Criteria</strong>
                  <ul>{activePrd.content.acceptance_criteria.map((s, i) => <li key={i}>{s}</li>)}</ul>
                  <strong>Metrics</strong>
                  <ul>{activePrd.content.metrics.map((s, i) => <li key={i}>{s}</li>)}</ul>
                  <strong>Open Questions</strong>
                  <ul>{activePrd.content.open_questions.map((s, i) => <li key={i}>{s}</li>)}</ul>
                </div>
              </div>

              {activePrd.alternatives.length > 0 && (
                <div>
                  <strong>Alternatives Considered</strong>
                  <table>
                    <thead>
                      <tr>
                        <th>Option</th>
                        <th>Pros</th>
                        <th>Cons</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activePrd.alternatives.map((a, i) => (
                        <tr key={i}>
                          <td>{a.option}</td>
                          <td>{a.pros}</td>
                          <td>{a.cons}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {isStakeholder && (
                <div style={{ marginTop: "1rem", paddingTop: "0.75rem", borderTop: "1px solid #e2e8f0" }}>
                  <h4>Stakeholder Approval (v{activePrd.version_number})</h4>
                  {openConflicts.length > 0 ? (
                    <div className="alert-error">
                      Approval is blocked until all {openConflicts.length} open conflict(s) are resolved.
                    </div>
                  ) : (
                    <div className="row">
                      <input
                        type="text"
                        value={approveNotes}
                        onChange={(e) => setApproveNotes(e.target.value)}
                        placeholder="Approval notes (optional)"
                        style={{ flex: 1 }}
                      />
                      <button
                        type="button"
                        className="success"
                        disabled={!!busyAction}
                        onClick={() => void handleApprovePrd(activePrd.version_number)}
                      >
                        Approve PRD v{activePrd.version_number} &amp; Create Tickets
                      </button>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* Stakeholder Feedback & Conflicts */}
      {(isStakeholderOrAdmin || data.conflicts.length > 0) && data.prd_versions.length > 0 && (
        <div className="card">
          <h3>Stakeholder Feedback &amp; Conflicts ({data.conflicts.length})</h3>
          {isStakeholderOrAdmin && (
            <form onSubmit={handleStakeholderFeedback} style={{ marginBottom: "1rem" }}>
              <div className="grid-2">
                <div>
                  <label htmlFor="fb-topic">Topic (optional)</label>
                  <input
                    id="fb-topic"
                    type="text"
                    value={fbTopic}
                    onChange={(e) => setFbTopic(e.target.value)}
                    placeholder="e.g. Data retention"
                  />
                </div>
                <div>
                  <label htmlFor="fb-stmt">Stakeholder Input</label>
                  <input
                    id="fb-stmt"
                    type="text"
                    value={fbStatement}
                    onChange={(e) => setFbStatement(e.target.value)}
                    required
                    placeholder="State requirement or constraint..."
                  />
                </div>
              </div>
              <button type="submit" style={{ marginTop: "0.5rem" }} disabled={!!busyAction}>
                Submit Stakeholder Input
              </button>
            </form>
          )}

          {data.conflicts.map((c) => (
            <div key={c.id} className="card" style={{ background: "#f8fafc" }}>
              <div className="space-between">
                <strong>Conflict #{c.id}: {c.topic}</strong>
                <span className={`badge ${c.status === "open" ? "badge-red" : "badge-green"}`}>
                  {c.status}
                </span>
              </div>
              <p><strong>{c.position_a_author_name}:</strong> {c.position_a_text}</p>
              <p><strong>{c.position_b_author_name}:</strong> {c.position_b_text}</p>
              {c.status === "resolved" ? (
                <div className="alert-info" style={{ marginBottom: 0 }}>
                  <strong>Decision:</strong> {c.decision} ({c.chosen_option}) — <em>{c.decision_reason}</em>
                </div>
              ) : isStakeholderOrAdmin ? (
                <div style={{ marginTop: "0.5rem" }}>
                  <div className="muted" style={{ marginBottom: "0.35rem" }}>
                    Options: {c.proposed_options.map((o) => o.option).join(" | ")}
                  </div>
                  <div className="grid-2">
                    <input
                      type="text"
                      placeholder="Chosen option"
                      value={conflictOption[c.id] || (c.proposed_options[0]?.option ?? "")}
                      onChange={(e) =>
                        setConflictOption((prev) => ({ ...prev, [c.id]: e.target.value }))
                      }
                    />
                    <input
                      type="text"
                      placeholder="Final decision statement"
                      value={conflictDecision[c.id] || ""}
                      onChange={(e) =>
                        setConflictDecision((prev) => ({ ...prev, [c.id]: e.target.value }))
                      }
                    />
                  </div>
                  <div className="row" style={{ marginTop: "0.45rem" }}>
                    <input
                      type="text"
                      placeholder="Decision reason (required)"
                      value={conflictReason[c.id] || ""}
                      onChange={(e) =>
                        setConflictReason((prev) => ({ ...prev, [c.id]: e.target.value }))
                      }
                      style={{ flex: 1 }}
                    />
                    <button
                      type="button"
                      disabled={!!busyAction}
                      onClick={() => {
                        if (!conflictOption[c.id] && c.proposed_options[0]?.option) {
                          setConflictOption((prev) => ({
                            ...prev,
                            [c.id]: c.proposed_options[0].option,
                          }));
                        }
                        void handleResolveConflict(c.id);
                      }}
                    >
                      Resolve Conflict
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}

      {/* Implementation Tickets */}
      {data.tickets.length > 0 && (
        <div className="card">
          <h3>Implementation Tickets ({data.tickets.length})</h3>
          <table>
            <thead>
              <tr>
                <th>Ticket</th>
                <th>Requirements</th>
                <th>Status</th>
                <th>Blocker</th>
                {isEngineerOrAdmin && <th>Update</th>}
              </tr>
            </thead>
            <tbody>
              {data.tickets.map((t) => (
                <tr key={t.id}>
                  <td>
                    <code>{t.id}</code>
                    <div>{t.title}</div>
                  </td>
                  <td>
                    {t.requirement_ids.map((rid) => (
                      <span key={rid} className="badge" style={{ marginRight: "0.25rem" }}>
                        {rid}
                      </span>
                    ))}
                  </td>
                  <td><span className="badge badge-blue">{t.status}</span></td>
                  <td>{t.blocker_reason || "—"}</td>
                  {isEngineerOrAdmin && (
                    <td>
                      <div className="row">
                        <select
                          value={ticketStatus[t.id] || t.status}
                          onChange={(e) =>
                            setTicketStatus((prev) => ({ ...prev, [t.id]: e.target.value }))
                          }
                          style={{ width: 130 }}
                        >
                          <option value="todo">todo</option>
                          <option value="in_progress">in_progress</option>
                          <option value="blocked">blocked</option>
                          <option value="done">done</option>
                        </select>
                        {(ticketStatus[t.id] || t.status) === "blocked" && (
                          <input
                            type="text"
                            placeholder="Blocker reason"
                            value={ticketBlocker[t.id] || ""}
                            onChange={(e) =>
                              setTicketBlocker((prev) => ({ ...prev, [t.id]: e.target.value }))
                            }
                            style={{ width: 180 }}
                          />
                        )}
                        <button
                          type="button"
                          disabled={!!busyAction}
                          onClick={() => void handleUpdateTicket(t.id)}
                        >
                          Save
                        </button>
                      </div>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Audit Timeline */}
      <div className="card">
        <h3>Audit Timeline ({data.audit_log.length})</h3>
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Event</th>
              <th>Actor</th>
              <th>Model / Tokens</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {data.audit_log.map((a) => (
              <tr key={a.id}>
                <td className="muted">{new Date(a.created_at).toLocaleString()}</td>
                <td><code>{a.event_type}</code></td>
                <td>{a.actor}</td>
                <td className="muted">
                  {a.model_used ? `${a.model_used} (${a.total_tokens ?? 0} tok)` : "—"}
                </td>
                <td className="muted" style={{ maxWidth: 340, wordBreak: "break-word" }}>
                  {JSON.stringify(a.details)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
