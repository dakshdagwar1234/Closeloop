export type RoleName = "requester" | "stakeholder" | "engineer" | "admin";

export interface AuthUser {
  id: string;
  username: string;
  display_name: string;
  role: RoleName;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: AuthUser;
}

export interface CaseSummary {
  id: string;
  thread_id: string;
  owner_id: string | null;
  title: string;
  status: string;
  turn_count: number;
  current_category: string | null;
  current_confidence: number | null;
  created_at: string;
  updated_at: string;
}

export interface MessageRecord {
  id: number;
  role: string;
  content: string;
  turn_number: number;
  created_at: string;
}

export interface FactRecord {
  fact_key: string;
  fact_value: string;
  status: "known" | "unknown";
  source_turn: number;
  updated_at: string;
}

export interface ClassificationRecord {
  id: number;
  category: string;
  confidence: number;
  evidence: string[];
  what_would_change: string;
  reasoning: string;
  duplicate_of_case_id: string | null;
  model_used: string;
  turn_number: number;
  is_current: boolean;
  created_at: string;
}

export interface ResolutionRecord {
  id: number;
  verdict: string;
  expected_behavior: string;
  actual_behavior: string;
  root_cause: string;
  cited_evidence: Array<{ source: string; detail: string }>;
  hypotheses: string[];
  patches: Array<Record<string, unknown>>;
  repro_test_path: string | null;
  repro_test_output: string | null;
  verification_test_output: string | null;
  retry_count: number;
  demo_wrong_first_patch: boolean;
  pr_branch: string | null;
  pr_number: number | null;
  pr_url: string | null;
  created_at: string;
}

export interface PRDRequirement {
  id: string;
  text: string;
  source: string;
  priority: string;
  status: string;
}

export interface PRDVersionRecord {
  id: number;
  case_id: string;
  version_number: number;
  status: string;
  content: {
    problem: string;
    users: string;
    current_process: string;
    baseline: string;
    scope: string[];
    out_of_scope: string[];
    requirements: PRDRequirement[];
    edge_cases: string[];
    open_questions: string[];
    acceptance_criteria: string[];
    metrics: string[];
  };
  diff_from_previous: {
    is_initial?: boolean;
    changed_fields?: string[];
    added_requirements?: string[];
    updated_requirements?: string[];
    preserved_agreed_ids?: string[];
    open_questions_added?: string[];
    open_questions_resolved?: string[];
  };
  discovery_questions: string[];
  existing_capabilities: string[];
  alternatives: Array<{ option: string; pros: string; cons: string }>;
  created_by: string | null;
  model_used: string | null;
  created_at: string;
}

export interface PRDConflictRecord {
  id: number;
  case_id: string;
  prd_version_id: number | null;
  topic: string;
  position_a_author_name: string;
  position_a_text: string;
  position_b_author_name: string;
  position_b_text: string;
  proposed_options: Array<{ option: string; impact: string }>;
  status: "open" | "resolved";
  chosen_option: string | null;
  decision: string | null;
  decision_reason: string | null;
  decided_by: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface PRDApprovalRecord {
  id: number;
  case_id: string;
  prd_version_id: number;
  version_number: number;
  approved_by: string;
  notes: string | null;
  created_at: string;
}

export interface TicketRecord {
  id: string;
  case_id: string;
  prd_version_id: number;
  title: string;
  description: string;
  requirement_ids: string[];
  status: "todo" | "in_progress" | "blocked" | "done";
  blocker_reason: string | null;
  assigned_to: string | null;
  created_at: string;
  updated_at: string;
}

export interface AuditRecord {
  id: number;
  event_type: string;
  actor: string;
  model_used: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  latency_ms: number | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface NotificationRecord {
  id: number;
  recipient_id: string;
  case_id: string;
  notification_type: string;
  message: string;
  read: boolean;
  created_at: string;
}

export interface CaseDetail {
  case_id: string;
  thread_id: string;
  owner_id: string | null;
  title: string;
  status: string;
  turn_count: number;
  assistant_message: string | null;
  questions: string[];
  missing_info: string[];
  known_facts: FactRecord[];
  unknown_items: FactRecord[];
  current_classification: ClassificationRecord | null;
  duplicate_check: { is_duplicate: boolean; matched_case_id: string | null; reason: string } | null;
  resolution: ResolutionRecord | null;
  prd_versions: PRDVersionRecord[];
  conflicts: PRDConflictRecord[];
  approvals: PRDApprovalRecord[];
  tickets: TicketRecord[];
  classification_history: ClassificationRecord[];
  messages: MessageRecord[];
  audit_log: AuditRecord[];
  created_at: string;
  updated_at: string;
}
