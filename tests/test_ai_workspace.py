"""No-network checks for AI controls, grounding, approvals and FinOps capture."""
import datetime as dt

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import User, Run, RunRow, AISetting, AIUsage, AIInteraction, AISuggestion
from app import ai_service
from app.routers.ai import update_settings
from app.secrets_store import (OPENROUTER_KEY, ANTHROPIC_KEY, set_secret, get_secret,
                               delete_secret, openrouter_status, anthropic_status)
from app.models import AppSecret
from starlette.requests import Request


def main():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(engine)
    with Session() as db:
        user = User(email="ai@test.local", name="AI Tester", password_hash="x", role="admin")
        db.add(user); db.flush()
        run = Run(label="August", period_month="Aug-26", period_start=dt.date(2026, 8, 1),
                  financial_year="2026-2027", created_by_id=user.id, stats="{}")
        db.add(run); db.flush()
        row = RunRow(run_id=run.id, voucher_id="2026-08-10|JV|42", head="Expenses",
            year="2026-2027", month="Aug-26", voucher_date=dt.date(2026, 8, 10),
            voucher_type="JV", voucher_no="42", project="Project A", account_name="Rent",
            account_head="Expense", ledger="Vendor One", ledger_raw="Vendor One",
            gstin="19AADFO9095N1ZC", debit=1000, closing=1000, eligibility="Eligible",
            gst_status="Registered", rcm=False, party_source="creditors_exact", flags="")
        db.add(row)
        db.add(AISetting(id=1, enabled=True, explain_classification=True,
                         creditor_suggestions=True, model="test-claude", max_tokens=500,
                         input_cost_per_million=2, output_cost_per_million=10))
        db.commit()

        context, refs = ai_service.row_context(row)
        assert context["voucher_id"] == "2026-08-10|JV|42"
        assert context["ledger"] == "Vendor One" and context["gstin"] == "19AADFO9095N1ZC"
        assert "creditor match" in context["applied_rule"]

        question_data, question_refs = ai_service.question_context(
            db, "Show Vendor One voucher 42", run
        )
        assert question_data["retrieval"]["rows_included"] == 1
        assert question_data["retrieval"]["maximum_rows"] == 300
        assert question_data["locally_retrieved_rows"][0]["row_id"] == row.id
        assert f"run_row:{row.id}" in question_refs
        strict_results, _ = ai_service.question_context(
            db, "How do I freeze a completed month?", run)
        assert "portal_user_guide" not in strict_results
        guide_data, guide_refs = ai_service.guide_only_context(
            "How do I freeze a completed month?")
        assert guide_data["scope"] == "portal user guide only"
        assert "portal_user_guide" in guide_data and "runs" not in guide_data
        assert any("Freeze" in ref for ref in guide_refs)

        portfolio_data, portfolio_refs = ai_service.portfolio_context(db)
        assert portfolio_data["run_count"] == 1
        assert portfolio_data["runs"][0]["run_id"] == run.id
        assert "locally_retrieved_rows" not in portfolio_data
        assert f"run:{run.id}" in portfolio_refs

        captured = {}
        def transport(payload):
            captured.update(payload)
            return ({"content": [{"type": "text", "text": "Grounded explanation"}],
                     "usage": {"input_tokens": 100, "output_tokens": 20,
                               "cache_creation_input_tokens": 5, "cache_read_input_tokens": 10}},
                    "req_test_123")
        interaction = ai_service.ask(db, user, "explain_classification", run,
                                     "Explain this row", context, refs, transport=transport)
        assert interaction.response == "Grounded explanation"
        assert "2026-08-10|JV|42" in captured["messages"][1]["content"]
        usage = db.scalar(select(AIUsage))
        assert usage.success and usage.request_id == "req_test_123"
        assert usage.input_tokens == 100 and usage.output_tokens == 20
        assert round(usage.estimated_cost_usd, 7) == round((115 * 2 + 20 * 10) / 1_000_000, 7)
        assert db.scalar(select(AIInteraction)).source_refs == '["run_row:1", "voucher:2026-08-10|JV|42"]'
        assert db.scalar(select(AISuggestion)) is None

        cfg = db.get(AISetting, 1)
        cfg.explain_classification = False
        db.commit()
        try:
            ai_service.ask(db, user, "explain_classification", run, "x", context, refs,
                           transport=transport)
            raise AssertionError("disabled capability should not run")
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 403

        request = Request({"type": "http", "method": "POST", "path": "/gst8020/ai/settings",
                           "headers": [], "query_string": b"", "server": ("test", 80),
                           "scheme": "http", "session": {}})
        response = update_settings(request, enabled="1", explain_classification="1",
            monthly_risk_summary="1", group_rectifications="", results_qa="1",
            creditor_suggestions="", draft_narratives="1", provider="openrouter",
            model="test-claude-2", openrouter_model="", anthropic_model="",
            max_tokens=800, input_cost_per_million=3, output_cost_per_million=12,
            monthly_budget_usd=25, user=user, db=db)
        assert response.status_code == 303
        cfg = db.get(AISetting, 1)
        assert cfg.enabled and cfg.results_qa and cfg.draft_narratives
        assert not cfg.monthly_risk_summary and not cfg.group_rectifications
        assert cfg.model == "test-claude-2" and cfg.monthly_budget_usd == 25

        secret = set_secret(db, OPENROUTER_KEY, "sk-or-test-secret-value-123456", user)
        db.commit()
        assert get_secret(db, OPENROUTER_KEY) == "sk-or-test-secret-value-123456"
        stored = db.get(AppSecret, OPENROUTER_KEY)
        assert "sk-or-test" not in stored.encrypted_value
        assert openrouter_status(db)["source"] == "Admin UI"
        assert secret.fingerprint.startswith("sha256:")

        original_request = ai_service._request
        try:
            ai_service._request = lambda payload, key: (
                {"choices": [{"message": {"content": "CONNECTION_OK"}}],
                 "usage": {"prompt_tokens": 6, "completion_tokens": 2}},
                "req_connection_test",
            )
            connection = ai_service.test_connection(db, user)
            assert connection["response"] == "CONNECTION_OK"
            connection_usage = db.scalar(select(AIUsage).where(
                AIUsage.capability == "connection_test"))
            assert connection_usage.success and connection_usage.request_id == "req_connection_test"
        finally:
            ai_service._request = original_request

        # Deliberately avoid a real-provider key prefix so repository secret
        # scanners can distinguish this synthetic fixture from a leaked key.
        direct_secret = set_secret(db, ANTHROPIC_KEY, "anthropic-test-secret-value-123456", user)
        cfg.provider = "anthropic"
        cfg.anthropic_model = "claude-sonnet-5"
        cfg.explain_classification = True
        db.commit()
        assert anthropic_status(db)["source"] == "Admin UI"
        assert direct_secret.fingerprint.startswith("sha256:")
        captured_direct = {}
        def direct_transport(payload):
            captured_direct.update(payload)
            return ({"content": [{"type": "text", "text": "Direct grounded explanation"}],
                     "usage": {"input_tokens": 80, "output_tokens": 12}}, "req_direct_1")
        direct = ai_service.ask(db, user, "explain_classification", run,
                                "Explain directly", context, refs, transport=direct_transport)
        assert direct.response == "Direct grounded explanation"
        assert captured_direct["model"] == "claude-sonnet-5"
        assert captured_direct["system"] == ai_service.SYSTEM
        assert len(captured_direct["messages"]) == 1
        direct_usage = db.scalar(select(AIUsage).where(AIUsage.request_id == "req_direct_1"))
        assert direct_usage.provider == "anthropic" and direct_usage.success

        original_direct_request = ai_service._request_anthropic
        try:
            ai_service._request_anthropic = lambda payload, key: (
                {"content": [{"type": "text", "text": "CONNECTION_OK"}],
                 "usage": {"input_tokens": 5, "output_tokens": 2}},
                "req_anthropic_connection",
            )
            direct_connection = ai_service.test_connection(db, user, "anthropic")
            assert direct_connection["provider"] == "anthropic"
            assert direct_connection["response"] == "CONNECTION_OK"
        finally:
            ai_service._request_anthropic = original_direct_request

        assert delete_secret(db, OPENROUTER_KEY)
        assert delete_secret(db, ANTHROPIC_KEY)
        db.commit()
        assert get_secret(db, OPENROUTER_KEY) == ""
    print("PASS: OpenRouter and Anthropic-direct grounding, controls and FinOps telemetry")


if __name__ == "__main__":
    main()
