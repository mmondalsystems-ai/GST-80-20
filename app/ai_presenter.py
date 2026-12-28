"""Presentation helpers for safe, polished AI narratives and digest PDFs."""
from __future__ import annotations

import io
import re
from xml.sax.saxutils import escape


def _clean(value: str) -> str:
    value = str(value or "").strip()
    value = re.sub(r"^#{1,6}\s*", "", value)
    value = re.sub(r"^\*\*(.*?)\*\*:?$", r"\1", value)
    value = value.replace("**", "").replace("__", "")
    return value.strip().rstrip(":")


def response_sections(text: str) -> list[dict]:
    """Parse constrained Markdown-like output without rendering arbitrary HTML."""
    sections: list[dict] = []
    current = {"title": "Response", "paragraphs": [], "bullets": []}

    def finish():
        nonlocal current
        if current["paragraphs"] or current["bullets"] or current["title"] != "Response":
            sections.append(current)

    paragraph: list[str] = []

    def finish_paragraph():
        if paragraph:
            current["paragraphs"].append(" ".join(paragraph).strip())
            paragraph.clear()

    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            finish_paragraph()
            continue
        is_heading = (line.startswith("#") or
                      (line.startswith("**") and line.endswith(("**", "**:"))))
        if is_heading:
            finish_paragraph(); finish()
            current = {"title": _clean(line), "paragraphs": [], "bullets": []}
            continue
        bullet = re.match(r"^(?:[-*•]|\d+[.)])\s+(.*)$", line)
        if bullet:
            finish_paragraph()
            current["bullets"].append(_clean(bullet.group(1)))
        else:
            paragraph.append(_clean(line))
    finish_paragraph(); finish()
    if not sections:
        sections = [{"title": "Response", "paragraphs": [str(text or "")], "bullets": []}]
    return sections


def _ascii_pdf(value: str) -> str:
    return (str(value or "").replace("₹", "INR ").replace("–", "-")
            .replace("—", "-").replace("‑", "-").replace("•", "-")
            .encode("latin-1", "replace").decode("latin-1"))


def digest_pdf(interaction, *, organisation: str, generated_by: str,
               metrics: dict | None = None) -> bytes:
    """Create a branded, paginated A4 digest from a stored interaction."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_RIGHT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.graphics.shapes import Drawing, Rect, String, Line
        from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
                                        Table, TableStyle, KeepTogether, PageBreak)
    except ImportError as exc:
        raise RuntimeError("PDF support is not installed. Run the deployment installer again.") from exc

    navy = colors.HexColor("#14233C")
    blue = colors.HexColor("#2457A6")
    pale = colors.HexColor("#EEF4FC")
    ink = colors.HexColor("#243247")
    muted = colors.HexColor("#66758A")
    line = colors.HexColor("#D9E1EC")
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=18*mm, leftMargin=18*mm,
                            topMargin=22*mm, bottomMargin=20*mm,
                            title="GST 80:20 Executive Digest", author=organisation)
    styles = getSampleStyleSheet()
    title = ParagraphStyle("DigestTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=23, leading=27, textColor=navy, spaceAfter=5*mm)
    eyebrow = ParagraphStyle("Eyebrow", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=8, leading=10, textColor=blue, spaceAfter=2*mm)
    heading = ParagraphStyle("Section", parent=styles["Heading2"], fontName="Helvetica-Bold",
        fontSize=12.5, leading=16, textColor=navy, spaceBefore=4*mm, spaceAfter=2*mm)
    body = ParagraphStyle("Body", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=9.3, leading=14, textColor=ink, spaceAfter=2.4*mm)
    bullet = ParagraphStyle("Bullet", parent=body, leftIndent=5*mm, firstLineIndent=-3.2*mm,
        bulletIndent=0, spaceAfter=1.8*mm)
    meta = ParagraphStyle("Meta", parent=body, fontSize=8.3, leading=11, textColor=muted)
    note = ParagraphStyle("Note", parent=meta, backColor=pale, borderColor=line,
        borderWidth=.5, borderPadding=7, spaceBefore=3*mm, spaceAfter=5*mm)

    scope = (f"{interaction.run.company_name or 'Portfolio'} - {interaction.run.period_month} - "
             f"{interaction.run.label}" if interaction.run else "All active company calculations")
    created = interaction.created_at.strftime("%d %B %Y, %I:%M %p")

    def footer(canvas, document):
        canvas.saveState()
        width, _ = A4
        canvas.setStrokeColor(line); canvas.line(18*mm, 14*mm, width-18*mm, 14*mm)
        canvas.setFont("Helvetica", 7.5); canvas.setFillColor(muted)
        canvas.drawString(18*mm, 9.5*mm, _ascii_pdf(f"{organisation} | GST 80:20 | Confidential"))
        canvas.drawRightString(width-18*mm, 9.5*mm, f"Page {document.page}")
        canvas.restoreState()

    story = [Paragraph("GST 80:20 - EXECUTIVE REPORT", eyebrow),
             Paragraph("Executive digest", title)]
    metadata = [
        [Paragraph("SCOPE", eyebrow), Paragraph("GENERATED", eyebrow), Paragraph("PREPARED BY", eyebrow)],
        [Paragraph(escape(_ascii_pdf(scope)), meta), Paragraph(escape(created), meta),
         Paragraph(escape(_ascii_pdf(generated_by)), meta)],
    ]
    table = Table(metadata, colWidths=[76*mm, 46*mm, 45*mm], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,-1), pale), ("BOX", (0,0), (-1,-1), .6, line),
        ("INNERGRID", (0,0), (-1,-1), .4, line), ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LEFTPADDING", (0,0), (-1,-1), 7), ("RIGHTPADDING", (0,0), (-1,-1), 7),
        ("TOPPADDING", (0,0), (-1,-1), 6), ("BOTTOMPADDING", (0,0), (-1,-1), 6),
    ]))
    story += [table, Spacer(1, 4*mm)]
    metrics = metrics or {}
    if metrics:
        def amount(value):
            return "INR {:,.2f}".format(float(value or 0))
        kpis = [
            [Paragraph("REGISTERED SHARE", eyebrow), Paragraph("ELIGIBLE SPEND", eyebrow),
             Paragraph("OPEN REVIEWS", eyebrow), Paragraph("INVOICE COVERAGE", eyebrow)],
            [Paragraph(f"<b>{metrics.get('pct', 0):.1f}%</b>", heading),
             Paragraph(f"<b>{amount(metrics.get('eligible'))}</b>", body),
             Paragraph(f"<b>{metrics.get('open_reviews', 0)}</b>", heading),
             Paragraph(f"<b>{metrics.get('invoice_pct', 0):.1f}%</b>", heading)],
        ]
        kpi_table = Table(kpis, colWidths=[42*mm, 55*mm, 35*mm, 35*mm], hAlign="LEFT")
        kpi_table.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (-1,-1), colors.HexColor("#F1F2F4")),
            ("BOX", (0,0), (-1,-1), .5, line), ("INNERGRID", (0,0), (-1,-1), .5, colors.white),
            ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 7),
            ("RIGHTPADDING", (0,0), (-1,-1), 7), ("TOPPADDING", (0,0), (-1,-1), 6),
            ("BOTTOMPADDING", (0,0), (-1,-1), 6),
        ]))
        story += [kpi_table, Spacer(1, 4*mm)]

        # A compact, Power BI-style visual layer generated entirely from stored data.
        chart_width, chart_height = 167*mm, 68*mm
        chart = Drawing(chart_width, chart_height)
        panel = colors.HexColor("#F4F5F7")
        green = colors.HexColor("#8FC31F")
        orange = colors.HexColor("#F2A41A")
        cyan = colors.HexColor("#2F9ED1")
        purple = colors.HexColor("#715081")
        dark = colors.HexColor("#354B66")
        soft = colors.HexColor("#DDE2E8")

        def label(x, y, value, size=7, colour=muted, bold=False):
            chart.add(String(x, y, _ascii_pdf(value), fontName="Helvetica-Bold" if bold else "Helvetica",
                             fontSize=size, fillColor=colour))

        gap = 4*mm
        half = (chart_width-gap)/2
        top_y, top_h = 39*mm, 27*mm
        chart.add(Rect(0, top_y, half, top_h, fillColor=panel, strokeColor=line, strokeWidth=.5))
        chart.add(Rect(half+gap, top_y, half, top_h, fillColor=panel, strokeColor=line, strokeWidth=.5))
        chart.add(Rect(0, top_y+top_h-1.4, half, 1.4, fillColor=green, strokeColor=green))
        chart.add(Rect(half+gap, top_y+top_h-1.4, half, 1.4, fillColor=cyan, strokeColor=cyan))

        registered_pct = min(100, max(0, float(metrics.get("registered_pct", metrics.get("pct", 0)) or 0)))
        label(5*mm, top_y+19*mm, "SPEND COMPOSITION", 6.7, blue, True)
        label(5*mm, top_y+14*mm, f"Registered {registered_pct:.1f}%", 11, dark, True)
        bar_x, bar_y, bar_w, bar_h = 5*mm, top_y+7*mm, half-10*mm, 4*mm
        chart.add(Rect(bar_x, bar_y, bar_w, bar_h, fillColor=soft, strokeColor=None))
        chart.add(Rect(bar_x, bar_y, bar_w*registered_pct/100, bar_h, fillColor=green, strokeColor=None))
        chart.add(Line(bar_x+bar_w*.8, bar_y-1.5, bar_x+bar_w*.8, bar_y+bar_h+1.5,
                       strokeColor=dark, strokeWidth=1))
        label(bar_x, top_y+3*mm, "Registered", 6.5, muted)
        label(bar_x+bar_w-21*mm, top_y+3*mm, "80% threshold", 6.5, muted)

        control_x = half+gap+5*mm
        control_w = half-10*mm
        label(control_x, top_y+19*mm, "CONTROL READINESS", 6.7, blue, True)
        controls = [("Invoice evidence", float(metrics.get("invoice_pct", 0) or 0), cyan),
                    ("Reviews resolved", float(metrics.get("review_pct", 0) or 0), purple)]
        for idx, (name, pct_value, colour) in enumerate(controls):
            pct_value = min(100, max(0, pct_value))
            y = top_y+(12-idx*8)*mm
            label(control_x, y+2.2*mm, name, 6.7, dark)
            label(control_x+control_w-10*mm, y+2.2*mm, f"{pct_value:.0f}%", 6.7, dark, True)
            chart.add(Rect(control_x, y-1*mm, control_w, 2.2*mm, fillColor=soft, strokeColor=None))
            chart.add(Rect(control_x, y-1*mm, control_w*pct_value/100, 2.2*mm,
                           fillColor=colour, strokeColor=None))

        lower_h = 35*mm
        chart.add(Rect(0, 0, chart_width, lower_h, fillColor=panel, strokeColor=line, strokeWidth=.5))
        chart.add(Rect(0, lower_h-1.4, chart_width, 1.4, fillColor=orange, strokeColor=orange))
        label(5*mm, lower_h-7*mm, "PROJECT PERFORMANCE", 6.7, blue, True)
        label(5*mm, lower_h-12*mm, "Registered share by project", 9.5, dark, True)
        projects = list(metrics.get("projects") or [])[:4]
        if projects:
            name_w, value_w = 36*mm, 12*mm
            proj_bar_w = chart_width-10*mm-name_w-value_w
            for idx, project in enumerate(projects):
                y = lower_h-(18+idx*4.2)*mm
                pct_value = min(100, max(0, float(project.get("pct", 0) or 0)))
                project_name = str(project.get("name") or "Unassigned")
                if len(project_name) > 24:
                    project_name = project_name[:22]+"..."
                label(5*mm, y, project_name, 6.4, dark)
                x = 5*mm+name_w
                chart.add(Rect(x, y-.8*mm, proj_bar_w, 2.2*mm, fillColor=soft, strokeColor=None))
                chart.add(Rect(x, y-.8*mm, proj_bar_w*pct_value/100, 2.2*mm,
                               fillColor=green if pct_value >= 80 else orange, strokeColor=None))
                chart.add(Line(x+proj_bar_w*.8, y-1.2*mm, x+proj_bar_w*.8, y+1.8*mm,
                               strokeColor=dark, strokeWidth=.6))
                label(x+proj_bar_w+2*mm, y, f"{pct_value:.1f}%", 6.4, dark, True)
        else:
            label(5*mm, 11*mm, "No project-level rows are available for this scope.", 7.5, muted)
        story += [chart, Spacer(1, 4*mm)]
    story += [Paragraph(
        "AI-assisted management narrative based only on stored calculation and review data. "
        "Validate material conclusions against the detailed report before external use.", note)]

    for index, section in enumerate(response_sections(interaction.response), 1):
        elements = [Paragraph(escape(_ascii_pdf(section["title"])), heading)]
        elements.extend(Paragraph(escape(_ascii_pdf(item)), body)
                        for item in section["paragraphs"])
        elements.extend(Paragraph(escape(_ascii_pdf(item)), bullet, bulletText="-")
                        for item in section["bullets"])
        story.append(KeepTogether(elements) if len(elements) <= 5 else elements[0])
        if len(elements) > 5:
            story.extend(elements[1:])

    refs = []
    try:
        import json
        refs = json.loads(interaction.source_refs or "[]")
    except (ValueError, TypeError):
        pass
    if refs:
        story += ([PageBreak()] if len(refs) > 12 else [Spacer(1, 6*mm)])
        story += [Paragraph("Evidence references", title),
                  Paragraph("Internal database references used to ground this narrative.", body)]
        for ref in refs:
            story.append(Paragraph(escape(_ascii_pdf(str(ref))), bullet, bulletText="-"))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
