export function statusBadgeClass(status: string | null | undefined): string {
  const s = (status || "").toLowerCase();
  if (
    s === "confirmed" ||
    s === "resolved" ||
    s === "approved" ||
    s === "done" ||
    s === "agreed" ||
    s === "resolved_no_code"
  ) {
    return "badge badge-green";
  }
  if (
    s === "pr_opened" ||
    s === "fixed_pr_opened" ||
    s === "prd_draft" ||
    s === "prd_drafted" ||
    s === "in_progress" ||
    s === "classified"
  ) {
    return "badge badge-blue";
  }
  if (s === "ready_for_confirmation" || s === "ready_for_prd" || s === "ready_for_investigation") {
    return "badge badge-teal";
  }
  if (
    s === "needs_human" ||
    s === "blocked" ||
    s === "conflict_blocked" ||
    s === "reopened" ||
    s === "rejected" ||
    s === "escalated"
  ) {
    return "badge badge-red";
  }
  if (s === "intake" || s === "open" || s === "pending" || s === "todo" || s === "needs_info" || s === "draft") {
    return "badge badge-amber";
  }
  if (s === "in_review" || s === "superseded") {
    return "badge badge-indigo";
  }
  return "badge badge-slate";
}

export function categoryBadgeClass(category: string | null | undefined): string {
  const c = (category || "").toLowerCase();
  if (c === "bug") return "badge badge-red";
  if (c === "feature") return "badge badge-indigo";
  if (c === "enhancement") return "badge badge-blue";
  if (c === "config_or_operational") return "badge badge-teal";
  if (c === "duplicate") return "badge badge-amber";
  return "badge badge-slate";
}

export function formatLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return value.replace(/_/g, " ");
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
