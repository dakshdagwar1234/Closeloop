"""Run one live Groq evaluation each for AI productivity discovery and two-stakeholder conflict."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from fastapi.testclient import TestClient

from backend.auth import seed_demo_users
from backend.config import settings
from backend.db import PostgresStore
from backend.llm import GroqClient
from backend.main import app, get_llm_client, get_store


RESULTS_PATH = Path(__file__).resolve().parent / "results.json"


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/auth/login", json={"username": username, "password": password})
    resp.raise_for_status()
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _collect_llm_stats(case_data: dict[str, Any]) -> dict[str, Any]:
    llm_events = [
        e
        for e in case_data.get("audit_log", [])
        if e.get("event_type") in ("llm_call", "llm_repair", "llm_fallback")
    ]
    return {
        "llm_calls": len(llm_events),
        "models_used": sorted({e["model_used"] for e in llm_events if e.get("model_used")}),
        "prompt_tokens": sum(int(e.get("prompt_tokens") or 0) for e in llm_events),
        "completion_tokens": sum(int(e.get("completion_tokens") or 0) for e in llm_events),
        "total_tokens": sum(int(e.get("total_tokens") or 0) for e in llm_events),
        "latency_ms": round(sum(float(e.get("latency_ms") or 0.0) for e in llm_events), 2),
    }


def main() -> int:
    if not settings.database_url or not settings.groq_api_key:
        print("ERROR: DATABASE_URL and GROQ_API_KEY must be configured.", file=sys.stderr)
        return 2

    store = PostgresStore(settings.database_url)
    store.open()
    seed_demo_users(store)
    llm = GroqClient()

    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_llm_client] = lambda: llm

    created_case_ids: list[str] = []
    if RESULTS_PATH.exists():
        output: dict[str, Any] = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
        output["run_at"] = datetime.now(timezone.utc).isoformat()
    else:
        output = {"run_at": datetime.now(timezone.utc).isoformat(), "runs": {}}

    try:
        models = llm.fetch_available_models()
        print(f"Groq models verified: primary={llm.primary_model} ({llm.primary_model in models})")

        client = TestClient(app)
        h_req1 = _login(client, "requester1", "requester123")
        h_sh1 = _login(client, "stakeholder1", "stakeholder123")
        h_sh2 = _login(client, "stakeholder2", "stakeholder123")

        # --- Run 1: "We need AI to improve agent productivity" ---
        existing_run1 = output.get("runs", {}).get("ai_productivity")
        if existing_run1 and not existing_run1.get("stopped_on_limit"):
            print("[SKIP 1] ai_productivity already completed.", flush=True)
        else:
            print("[RUN 1] 'We need AI to improve agent productivity'...", flush=True)
            r1 = client.post(
                "/cases",
                headers=h_req1,
                json={"message": "We need AI to improve agent productivity"},
            )
            r1.raise_for_status()
            c1 = r1.json()
            cid1 = c1["case_id"]
            created_case_ids.append(cid1)

            if c1["status"] == "needs_human":
                output["runs"]["ai_productivity"] = {"stopped_on_limit": True, "case": c1}
                print("[STOP] Run 1 hit LLM failure/limit; stopping.", flush=True)
                RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
                return 1

            if c1["status"] == "needs_info":
                r1b = client.post(
                    f"/cases/{cid1}/messages",
                    headers=h_req1,
                    json={
                        "message": (
                            "Collections agents manually type call wrap-up notes after borrower calls; "
                            "we want to speed up follow-ups, but baseline wrap-up time is unknown."
                        )
                    },
                )
                r1b.raise_for_status()
                c1 = r1b.json()

            prd1_resp = client.post(f"/cases/{cid1}/prd", headers=h_req1, json={})
            if prd1_resp.status_code != 200:
                output["runs"]["ai_productivity"] = {
                    "stopped_on_limit": True,
                    "status_code": prd1_resp.status_code,
                    "detail": prd1_resp.text,
                }
                print(f"[STOP] PRD generation stopped ({prd1_resp.status_code}): {prd1_resp.text}", flush=True)
                RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
                return 1

            c1_final = client.get(f"/cases/{cid1}", headers=h_req1).json()
            prd_v1 = prd1_resp.json()
            stats1 = _collect_llm_stats(c1_final)
            output["runs"]["ai_productivity"] = {
                "case_id": cid1,
                "category": c1_final["current_classification"]["category"] if c1_final.get("current_classification") else None,
                "status": c1_final["status"],
                "discovery_questions": prd_v1["discovery_questions"],
                "existing_capabilities": prd_v1["existing_capabilities"],
                "alternatives": prd_v1["alternatives"],
                "prd_v1": prd_v1["content"],
                "stats": stats1,
            }
            print(
                f"[DONE 1] cat={output['runs']['ai_productivity']['category']} "
                f"baseline={prd_v1['content']['baseline']} "
                f"questions={len(prd_v1['discovery_questions'])} "
                f"alts={len(prd_v1['alternatives'])} tokens={stats1['total_tokens']}",
                flush=True,
            )
            # Clean Run 1 before Run 2 so Postgres FTS does not match Run 1 as a duplicate.
            with store.connection() as conn:
                conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (cid1,))
                conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (cid1,))
                conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (cid1,))
                conn.execute("DELETE FROM cases WHERE id = %s", (cid1,))
            created_case_ids.remove(cid1)

        # --- Run 2: Two-stakeholder conflict ---
        print("[RUN 2] Two-stakeholder conflict...", flush=True)
        r2 = client.post(
            "/cases",
            headers=h_req1,
            json={"message": "Add automated post-call summary notes for collections agents after borrower calls."},
        )
        r2.raise_for_status()
        c2 = r2.json()
        cid2 = c2["case_id"]
        created_case_ids.append(cid2)

        if c2["status"] == "needs_human":
            output["runs"]["two_stakeholder_conflict"] = {"stopped_on_limit": True, "case": c2}
            print("[STOP] Run 2 hit LLM failure/limit; stopping.", flush=True)
            RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
            return 1

        if c2["status"] == "needs_info":
            r2b = client.post(
                f"/cases/{cid2}/messages",
                headers=h_req1,
                json={"message": "Currently agents type notes manually; this would be a brand-new post-call summary feature."},
            )
            r2b.raise_for_status()
            c2 = r2b.json()

        p2_resp = client.post(f"/cases/{cid2}/prd", headers=h_req1, json={})
        if p2_resp.status_code != 200:
            output["runs"]["two_stakeholder_conflict"] = {
                "stopped_on_limit": True,
                "status_code": p2_resp.status_code,
                "detail": p2_resp.text,
            }
            RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
            return 1

        fb1 = client.post(
            f"/cases/{cid2}/prd/feedback",
            headers=h_sh1,
            json={
                "topic": "Summary retention",
                "statement": "We must store all call summary notes for 90 days for compliance audit.",
            },
        )
        if fb1.status_code != 200:
            output["runs"]["two_stakeholder_conflict"] = {
                "stopped_on_limit": True,
                "status_code": fb1.status_code,
                "detail": fb1.text,
            }
            RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
            return 1

        fb2 = client.post(
            f"/cases/{cid2}/prd/feedback",
            headers=h_sh2,
            json={
                "topic": "Summary retention",
                "statement": "Never store or persist call summary notes after the agent closes the screen for privacy.",
            },
        )
        if fb2.status_code != 200:
            output["runs"]["two_stakeholder_conflict"] = {
                "stopped_on_limit": True,
                "status_code": fb2.status_code,
                "detail": fb2.text,
            }
            RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
            return 1

        fb2_data = fb2.json()
        conflict = fb2_data.get("conflict")
        latest_ver = fb2_data["prd_version"]["version_number"]
        blocked_status = None
        resolved_data = None
        approved_data = None

        if conflict:
            blocked_resp = client.post(
                f"/cases/{cid2}/prd/approve",
                headers=h_sh1,
                json={"version": latest_ver},
            )
            blocked_status = blocked_resp.status_code

            chosen = (
                conflict["proposed_options"][0]["option"]
                if conflict.get("proposed_options")
                else "30-day masked retention"
            )
            res_resp = client.post(
                f"/cases/{cid2}/prd/conflicts/{conflict['id']}/resolve",
                headers=h_sh1,
                json={
                    "chosen_option": chosen,
                    "decision": f"Adopt {chosen}",
                    "reason": "Balances compliance audit trail with borrower privacy.",
                },
            )
            if res_resp.status_code != 200:
                output["runs"]["two_stakeholder_conflict"] = {
                    "stopped_on_limit": True,
                    "status_code": res_resp.status_code,
                    "detail": res_resp.text,
                }
                RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
                return 1
            resolved_data = res_resp.json()
            approved_ver = resolved_data["prd_version"]["version_number"]
            app_resp = client.post(
                f"/cases/{cid2}/prd/approve",
                headers=h_sh1,
                json={"version": approved_ver, "notes": "Approved after conflict resolution"},
            )
            app_resp.raise_for_status()
            approved_data = app_resp.json()

        c2_final = client.get(f"/cases/{cid2}", headers=h_req1).json()
        stats2 = _collect_llm_stats(c2_final)
        output["runs"]["two_stakeholder_conflict"] = {
            "case_id": cid2,
            "status": c2_final["status"],
            "conflict_detected": fb2_data["conflict_detected"],
            "conflict": conflict,
            "approval_blocked_status": blocked_status,
            "prd_versions_count": len(c2_final["prd_versions"]),
            "approved_version": approved_data["approval"]["version_number"] if approved_data else None,
            "tickets_created": len(approved_data["tickets"]) if approved_data else 0,
            "stats": stats2,
        }
        RESULTS_PATH.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
        print(
            f"[DONE 2] conflict_detected={fb2_data['conflict_detected']} "
            f"blocked_status={blocked_status} prd_versions={len(c2_final['prd_versions'])} "
            f"tickets={output['runs']['two_stakeholder_conflict']['tickets_created']} "
            f"tokens={stats2['total_tokens']}",
            flush=True,
        )
        return 0
    finally:
        app.dependency_overrides.clear()
        with store.connection() as conn:
            for cid in created_case_ids:
                conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM cases WHERE id = %s", (cid,))
        llm.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
