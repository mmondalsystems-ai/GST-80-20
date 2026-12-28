"""No-network checks for structured AI presentation and digest PDF output."""
import datetime as dt
from types import SimpleNamespace

from app.ai_presenter import response_sections, digest_pdf


def main():
    text = """## Executive summary
The stored calculation is above threshold.

## Priority actions
- Resolve **14 open items**.
- Confirm the company mapping.
"""
    sections = response_sections(text)
    assert [section["title"] for section in sections] == ["Executive summary", "Priority actions"]
    assert sections[1]["bullets"][0] == "Resolve 14 open items."

    interaction = SimpleNamespace(
        response=text,
        source_refs='["run:2", "rectification:14"]',
        created_at=dt.datetime(2026, 11, 27, 12, 0),
        run=SimpleNamespace(company_name="OSWAL RESIDENTIAL BUILDINGS PVT LTD",
                            period_month="Aug-26", label="Approved run"),
    )
    content = digest_pdf(interaction, organisation="Oswal Group", generated_by="Administrator")
    assert content.startswith(b"%PDF-") and len(content) > 2500
    assert b"/Type /Page" in content
    print("PASS: structured AI response and branded executive digest PDF")


if __name__ == "__main__":
    main()
