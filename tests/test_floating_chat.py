"""No-network contract checks for the global floating assistant."""
import datetime as dt
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.db import Base
from app.models import User, Run, AISetting, AIInteraction
from app.routers import ai as router


def main():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(engine)
    with Session() as db:
        user = User(email="chat@test.local", name="Chat Tester", password_hash="x", role="admin")
        db.add(user); db.flush()
        run = Run(label="August review", company_name="Oswal", period_month="Aug-26",
                  period_start=dt.date(2026, 8, 1), financial_year="2026-2027",
                  created_by_id=user.id, stats="{}")
        db.add(run)
        db.add(AISetting(id=1, enabled=True, results_qa=True, draft_narratives=True,
                         model="anthropic/claude-sonnet-5.5"))
        db.commit()

        original_key_check = router.service.api_key_configured
        original_ask = router.service.ask
        try:
            router.service.api_key_configured = lambda _db: True
            config = router.chat_config(user=user, db=db)
            assert config["available"] is True
            assert config["runs"] == [{"id": run.id,
                "label": "2027-2028 → Oswal → All projects → August review · Aug-26"}]
            assert "history" not in config

            captured = {}
            def fake_ask(session, signed_in, capability, selected_run, question, data, refs):
                captured.clear(); captured.update(data)
                item = AIInteraction(user_id=signed_in.id,
                    run_id=selected_run.id if selected_run else None,
                    capability=capability, question=question,
                    response="## Answer\nThe stored result is grounded.\n\n## Next action\n- Review the open item.",
                    source_refs=json.dumps(refs))
                session.add(item); session.flush()
                return item

            router.service.ask = fake_ask
            request = Request({"type": "http", "method": "POST", "path": "/gst8020/ai/chat",
                               "headers": [], "query_string": b"", "server": ("test", 80),
                               "scheme": "http", "session": {}})
            answer = router.chat_answer(request, run_id=run.id, source="results",
                                        question="What requires review?", user=user, db=db)
            assert answer["ok"] is True and answer["interaction_id"]
            assert answer["sections"][0]["title"] == "Answer"
            assert answer["scope"] == "2027-2028 → Oswal → All projects → August review · Aug-26"
            assert db.get(AIInteraction, answer["interaction_id"]).capability == "results_qa"
            guide_answer = router.chat_answer(request, run_id=run.id, source="guide",
                question="How do I freeze a completed month?", user=user, db=db)
            assert guide_answer["scope"] == "User guide"
            assert captured["scope"] == "portal user guide only"
            assert "portal_user_guide" in captured
            assert "runs" not in captured and "locally_retrieved_rows" not in captured
            result_again = router.chat_answer(request, run_id=run.id, source="results",
                question="How do I freeze a completed month?", user=user, db=db)
            assert result_again["source"] == "results"
            assert captured["answer_source"] == "calculation results only"
            assert "portal_user_guide" not in captured
        finally:
            router.service.api_key_configured = original_key_check
            router.service.ask = original_ask
    chat_js = (Path(__file__).resolve().parents[1] / "app" / "static" / "chat.js").read_text()
    base_html = (Path(__file__).resolve().parents[1] / "app" / "templates" / "base.html").read_text()
    assert "resetConversation" in chat_js and "data-chat-question" in chat_js
    assert 'payload.set("source", requestedSource)' in chat_js and "applySource" in chat_js
    assert 'data.source !== requestedSource' in chat_js
    assert 'name="source" form="chat-form"' in base_html
    print("PASS: floating assistant separates guide-only and calculation-result questions")


if __name__ == "__main__":
    main()
