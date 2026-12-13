"""Step 4 PRD approval, idempotent ticket creation, follow-ups, and confirm/reopen service."""

from typing import Any, Optional

from fastapi import HTTPException

from backend.auth import AuthUser, assert_requester_confirm_access
from backend.db import PostgresStore


class ApprovalAndFollowupService:
    """Manages stakeholder approvals, idempotent requirement-linked tickets, follow-ups, and confirm/reopen."""

    def __init__(self, store: PostgresStore) -> None:
        self.store = store

    def approve_prd(
        self,
        case_id: str,
        stakeholder: AuthUser,
        *,
        version_number: int,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")

        prd_ver = self.store.get_prd_version(case_id, version_number)
        if prd_ver is None:
            raise HTTPException(
                status_code=404,
                detail=f"PRD version {version_number} not found for case {case_id}.",
            )

        open_conflicts = self.store.get_conflicts(case_id, status="open")
        if open_conflicts:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot approve PRD while {len(open_conflicts)} conflict(s) remain unresolved: "
                    + ", ".join(c["topic"] for c in open_conflicts)
                ),
            )

        existing_approval = self.store.get_approval_for_version(case_id, prd_ver["id"])
        existing_tickets = self.store.get_tickets_for_version(case_id, prd_ver["id"])
        if existing_approval is not None and existing_tickets:
            self.store.record_audit_event(
                case_id,
                event_type="prd_approval_idempotent_replay",
                actor=stakeholder.username,
                details={"version_number": version_number, "ticket_count": len(existing_tickets)},
            )
            return {
                "approval": existing_approval,
                "tickets": existing_tickets,
                "idempotent_replay": True,
            }

        approval = self.store.record_approval(
            case_id,
            prd_version_id=prd_ver["id"],
            version_number=version_number,
            approved_by=stakeholder.id,
            notes=notes,
        )
        self.store.record_audit_event(
            case_id,
            event_type="prd_approved",
            actor=stakeholder.username,
            details={"version_number": version_number, "prd_version_id": prd_ver["id"], "notes": notes},
        )

        # Create tickets deterministically once, every ticket linked to >= 1 requirement ID.
        tickets = existing_tickets
        if not tickets:
            reqs = prd_ver["content"].get("requirements") or []
            if not reqs:
                reqs = [
                    {
                        "id": "REQ-1",
                        "text": f"Implement approved PRD v{version_number}: {case['title']}",
                        "priority": "must",
                    }
                ]

            engineers = self.store.list_users_by_role("engineer")
            default_engineer = engineers[0]["id"] if engineers else None

            created: list[dict[str, Any]] = []
            short_case = case_id.replace("case-", "")[-8:]
            for idx, req in enumerate(reqs, start=1):
                req_id = req["id"]
                tkt_id = f"TKT-{short_case}-v{version_number}-{idx}"
                tkt = self.store.create_ticket(
                    ticket_id=tkt_id,
                    case_id=case_id,
                    prd_version_id=prd_ver["id"],
                    title=f"[{req_id}] {req['text'][:90]}",
                    description=f"Implement requirement {req_id} ({req.get('priority', 'must')}): {req['text']}",
                    requirement_ids=[req_id],
                    assigned_to=default_engineer,
                )
                created.append(tkt)
            tickets = created

            self.store.record_audit_event(
                case_id,
                event_type="tickets_created",
                actor="system",
                details={
                    "version_number": version_number,
                    "ticket_ids": [t["id"] for t in tickets],
                    "requirement_ids": [rid for t in tickets for rid in t["requirement_ids"]],
                },
            )

        self.store.update_case(case_id, status="in_progress")

        if case.get("owner_id"):
            self.store.create_notification(
                recipient_id=case["owner_id"],
                case_id=case_id,
                notification_type="prd_approved",
                message=(
                    f"PRD v{version_number} for '{case['title']}' was approved by "
                    f"{stakeholder.display_name}; {len(tickets)} implementation ticket(s) created."
                ),
            )

        return {
            "approval": approval,
            "tickets": tickets,
            "idempotent_replay": False,
        }

    def update_ticket(
        self,
        ticket_id: str,
        actor: AuthUser,
        *,
        status: Optional[str] = None,
        blocker_reason: Optional[str] = None,
        assigned_to: Optional[str] = None,
    ) -> dict[str, Any]:
        existing = self.store.get_ticket(ticket_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")

        if status == "blocked" and not (blocker_reason and blocker_reason.strip()):
            raise HTTPException(
                status_code=422,
                detail="blocker_reason is required when setting ticket status to 'blocked'.",
            )

        updated = self.store.update_ticket(
            ticket_id,
            status=status,
            blocker_reason=blocker_reason.strip() if blocker_reason else None,
            assigned_to=assigned_to,
        )
        assert updated is not None
        case = self.store.get_case(existing["case_id"])
        assert case is not None

        self.store.record_audit_event(
            case["id"],
            event_type="ticket_updated",
            actor=actor.username,
            details={
                "ticket_id": ticket_id,
                "old_status": existing["status"],
                "new_status": updated["status"],
                "blocker_reason": updated.get("blocker_reason"),
            },
        )

        if case.get("owner_id"):
            if updated["status"] == "blocked":
                self.store.create_notification(
                    recipient_id=case["owner_id"],
                    case_id=case["id"],
                    notification_type="blocker_alert",
                    message=f"Ticket {ticket_id} is blocked: {updated['blocker_reason']}",
                )
            else:
                self.store.create_notification(
                    recipient_id=case["owner_id"],
                    case_id=case["id"],
                    notification_type="progress_update",
                    message=f"Ticket {ticket_id} moved to '{updated['status']}'.",
                )

        all_tickets = self.store.get_tickets_for_case(case["id"])
        if all_tickets and all(t["status"] == "done" for t in all_tickets):
            self.store.update_case(case["id"], status="ready_for_confirmation")
            if case.get("owner_id"):
                self.store.create_notification(
                    recipient_id=case["owner_id"],
                    case_id=case["id"],
                    notification_type="progress_update",
                    message=f"All tickets for '{case['title']}' are done; please confirm or reopen.",
                )

        return updated

    def run_followups(self, actor: AuthUser) -> dict[str, Any]:
        """Scan active cases and emit reminders/progress notifications for approvals, missing info, and blockers."""
        cases = self.store.list_cases()
        stakeholders = self.store.list_users_by_role("stakeholder")
        engineers = self.store.list_users_by_role("engineer")
        created_notifications: list[dict[str, Any]] = []

        for case in cases:
            cid = case["id"]
            status = case["status"]
            if status in ("confirmed",):
                continue

            # 1. Missing info reminder to requester
            prd_versions = self.store.get_prd_versions(cid)
            latest_prd = prd_versions[-1] if prd_versions else None
            open_qs = (latest_prd["content"].get("open_questions") or []) if latest_prd else []

            if (status == "needs_info" or open_qs) and case.get("owner_id"):
                notif = self.store.create_notification(
                    recipient_id=case["owner_id"],
                    case_id=cid,
                    notification_type="missing_info_reminder",
                    message=(
                        f"Reminder: '{case['title']}' still needs information "
                        f"({len(open_qs)} open question(s))."
                    ),
                )
                created_notifications.append(notif)

            # 2. Open conflict or pending approval reminders to stakeholders
            open_conflicts = self.store.get_conflicts(cid, status="open")
            if open_conflicts:
                for st in stakeholders:
                    notif = self.store.create_notification(
                        recipient_id=st["id"],
                        case_id=cid,
                        notification_type="pending_approval_reminder",
                        message=(
                            f"Conflict decision required on '{case['title']}': "
                            f"{len(open_conflicts)} open conflict(s) blocking approval."
                        ),
                    )
                    created_notifications.append(notif)
            elif latest_prd and latest_prd["status"] == "draft":
                for st in stakeholders:
                    notif = self.store.create_notification(
                        recipient_id=st["id"],
                        case_id=cid,
                        notification_type="pending_approval_reminder",
                        message=(
                            f"Approval pending for '{case['title']}' PRD v{latest_prd['version_number']}."
                        ),
                    )
                    created_notifications.append(notif)

            # 3. Ticket blockers and progress updates
            tickets = self.store.get_tickets_for_case(cid)
            blocked = [t for t in tickets if t["status"] == "blocked"]
            if blocked:
                for eng in engineers:
                    notif = self.store.create_notification(
                        recipient_id=eng["id"],
                        case_id=cid,
                        notification_type="blocker_alert",
                        message=(
                            f"{len(blocked)} blocked ticket(s) on '{case['title']}': "
                            + "; ".join(f"{t['id']} ({t.get('blocker_reason')})" for t in blocked)
                        ),
                    )
                    created_notifications.append(notif)
                if case.get("owner_id"):
                    notif = self.store.create_notification(
                        recipient_id=case["owner_id"],
                        case_id=cid,
                        notification_type="blocker_alert",
                        message=f"Update: {len(blocked)} ticket(s) on '{case['title']}' are currently blocked.",
                    )
                    created_notifications.append(notif)
            elif tickets and case.get("owner_id"):
                done_count = sum(1 for t in tickets if t["status"] == "done")
                notif = self.store.create_notification(
                    recipient_id=case["owner_id"],
                    case_id=cid,
                    notification_type="progress_update",
                    message=f"Progress on '{case['title']}': {done_count}/{len(tickets)} ticket(s) done.",
                )
                created_notifications.append(notif)

        self.store.record_audit_event(
            None,
            event_type="followups_run",
            actor=actor.username,
            details={"notifications_created": len(created_notifications)},
        )
        return {
            "cases_scanned": len(cases),
            "notifications_created": len(created_notifications),
            "notifications": created_notifications,
        }

    def confirm_case(
        self,
        case_id: str,
        user: AuthUser,
        *,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
        assert_requester_confirm_access(case, user)

        updated = self.store.update_case(case_id, status="confirmed")
        msg_text = f"Requester confirmed resolution.{f' Notes: {notes}' if notes else ''}"
        self.store.add_message(case_id, "user", msg_text, int(case["turn_count"]) + 1)
        self.store.update_case(case_id, turn_count=int(case["turn_count"]) + 1)

        self.store.record_audit_event(
            case_id,
            event_type="solution_confirmed",
            actor=user.username,
            details={"notes": notes, "category": case.get("current_category")},
        )

        for recipient in (
            self.store.list_users_by_role("stakeholder") + self.store.list_users_by_role("engineer")
        ):
            self.store.create_notification(
                recipient_id=recipient["id"],
                case_id=case_id,
                notification_type="solution_confirmed",
                message=f"Requester {user.display_name} confirmed '{case['title']}'.",
            )
        return updated

    def reopen_case(
        self,
        case_id: str,
        user: AuthUser,
        *,
        reason: str,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
        assert_requester_confirm_access(case, user)

        next_turn = int(case["turn_count"]) + 1
        updated = self.store.update_case(
            case_id,
            status="reopened",
            turn_count=next_turn,
            append_search_text=reason,
        )
        self.store.add_message(case_id, "user", f"Reopened case: {reason}", next_turn)

        self.store.record_audit_event(
            case_id,
            event_type="case_reopened",
            actor=user.username,
            details={"reason": reason, "category": case.get("current_category")},
        )

        for recipient in (
            self.store.list_users_by_role("stakeholder") + self.store.list_users_by_role("engineer")
        ):
            self.store.create_notification(
                recipient_id=recipient["id"],
                case_id=case_id,
                notification_type="case_reopened",
                message=f"Requester {user.display_name} reopened '{case['title']}': {reason}",
            )
        return updated
