"""Grounded conversation, executive digest and administrator AI controls."""
import datetime as dt
import difflib
import json
from collections import defaultdict

from fastapi import APIRouter, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response, JSONResponse
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (User, Run, RunRow, Rectification, Creditor, AISetting,
                      AIInteraction, AIUsage, AISuggestion, InvoiceLink)
from ..auth import require_user, require_editor, require_admin, require_csrf, audit
from ..templating import templates
from ..catalogue import SOLUTIONS
from .. import ai_service as service
from ..ai_presenter import response_sections, digest_pdf
from ..config import ORG_NAME
from ..invoice_rules import invoice_required
from ..secrets_store import (OPENROUTER_KEY, ANTHROPIC_KEY, openrouter_status,
                             anthropic_status, set_secret, delete_secret)

router = APIRouter(prefix="/gst8020/ai", tags=["ai"])


def _context(user, **kw):
    base = {"user": user, "solutions": SOLUTIONS, "module": "gst8020", "nav": "ai",
            "capabilities": service.CAPABILITIES}
    base.update(kw)
    return base


def _finops(db: Session, user: User):
    stmt = select(AIUsage)
    if not user.is_admin:
        stmt = stmt.where(AIUsage.user_id == user.id)
    rows = list(db.scalars(stmt.order_by(AIUsage.created_at.desc()).limit(1000)))
    month_start = dt.datetime.now(dt.timezone.utc).replace(day=1, hour=0, minute=0,
                                                            second=0, microsecond=0)
    month = [x for x in rows if x.created_at.replace(tzinfo=x.created_at.tzinfo or dt.timezone.utc) >= month_start]
    by_capability = defaultdict(lambda: {"requests": 0, "tokens": 0, "cost": 0.0, "errors": 0})
    daily = defaultdict(lambda: {"requests": 0, "tokens": 0, "cost": 0.0})
    by_provider = defaultdict(lambda: {"requests": 0, "tokens": 0, "cost": 0.0,
                                       "errors": 0})
    for x in month:
        total_tokens = x.input_tokens + x.output_tokens + x.cache_creation_tokens + x.cache_read_tokens
        item = by_capability[x.capability]
        item["requests"] += 1; item["tokens"] += total_tokens; item["cost"] += x.estimated_cost_usd
        item["errors"] += 0 if x.success else 1
        day = x.created_at.strftime("%d-%b")
        daily[day]["requests"] += 1; daily[day]["tokens"] += total_tokens
        daily[day]["cost"] += x.estimated_cost_usd
        provider = x.provider or "openrouter"
        pitem = by_provider[provider]
        pitem["requests"] += 1; pitem["tokens"] += total_tokens
        pitem["cost"] += x.estimated_cost_usd; pitem["errors"] += 0 if x.success else 1
    success = sum(1 for x in month if x.success)
    return {"rows": rows[:50], "month": month,
            "requests": len(month), "success_rate": (success / len(month) * 100 if month else 0),
            "tokens": sum(x.input_tokens + x.output_tokens + x.cache_creation_tokens + x.cache_read_tokens for x in month),
            "cost": sum(x.estimated_cost_usd for x in month),
            "latency": (sum(x.latency_ms for x in month) / len(month) if month else 0),
            "by_capability": dict(by_capability), "by_provider": dict(by_provider),
            "daily": dict(daily)}


def _executive_metrics(db: Session, interaction: AIInteraction | None, user: User,
                       run: Run | None = None) -> dict:
    scope_run = interaction.run if interaction else run
    runs = ([scope_run] if scope_run else list(db.scalars(
        select(Run).where(Run.status != "superseded"))))
    runs = [run for run in runs if run]
    ids = [run.id for run in runs]
    stats = [json.loads(run.stats or "{}") for run in runs]
    eligible = sum(float(item.get("eligible", 0) or 0) for item in stats)
    registered = sum(float(item.get("registered", 0) or 0) for item in stats)
    open_reviews = (db.scalar(select(func.count(Rectification.id)).where(
        Rectification.run_id.in_(ids),
        Rectification.status.in_(("open", "in_progress")))) or 0) if ids else 0
    invoice_rows = (list(db.scalars(select(RunRow).where(
        RunRow.run_id.in_(ids), RunRow.bill_no != ""))) if ids else [])
    required_bill_keys = {(row.run_id, row.bill_no) for row in invoice_rows
                          if invoice_required(row)}
    bills = len(required_bill_keys)
    invoice_links = (list(db.scalars(select(InvoiceLink).where(
        InvoiceLink.run_id.in_(ids),
        or_(InvoiceLink.user_id == user.id, InvoiceLink.is_manual.is_(True)),
        InvoiceLink.removed.is_(False)))) if ids else [])
    linked = len({(item.run_id, item.bill_no) for item in invoice_links}
                 & required_bill_keys)
    companies = {run.company_name or "Legacy company" for run in runs}
    project_totals = defaultdict(lambda: {"eligible": 0.0, "registered": 0.0})
    company_rows = []
    for run, item in zip(runs, stats):
        run_eligible = float(item.get("eligible", 0) or 0)
        run_registered = float(item.get("registered", 0) or 0)
        company_rows.append({"name": run.company_name or "Legacy company",
            "period": run.period_month, "eligible": run_eligible,
            "registered": run_registered,
            "pct": min(100, max(0, run_registered / run_eligible * 100 if run_eligible else 0))})
        for name, values in (item.get("by_project") or {}).items():
            project_totals[name]["eligible"] += float(values.get("eligible", 0) or 0)
            project_totals[name]["registered"] += float(values.get("registered", 0) or 0)
    projects = []
    for name, values in project_totals.items():
        value = values["registered"] / values["eligible"] * 100 if values["eligible"] else 0
        projects.append({"name": name, **values, "pct": min(100, max(0, value)),
                         "status": "On track" if value >= 80 else "Below threshold"})
    projects.sort(key=lambda item: item["eligible"], reverse=True)
    review_counts = dict(db.execute(select(Rectification.status, func.count(Rectification.id)).where(
        Rectification.run_id.in_(ids)).group_by(Rectification.status)).all()) if ids else {}
    closed_reviews = sum(int(review_counts.get(status, 0) or 0)
                         for status in ("resolved", "closed", "approved"))
    total_reviews = open_reviews + closed_reviews
    return {"pct": registered / eligible * 100 if eligible else 0,
            "eligible": eligible, "registered": registered,
            "unregistered": max(0, eligible - registered),
            "open_reviews": open_reviews, "invoice_pct": linked / bills * 100 if bills else 0,
            "linked_bills": linked, "bills": bills, "companies": len(companies),
            "runs": len(runs), "projects": projects[:6], "company_rows": company_rows[:8],
            "closed_reviews": closed_reviews, "total_reviews": total_reviews,
            "review_pct": closed_reviews / total_reviews * 100 if total_reviews else 100,
            "registered_pct": registered / eligible * 100 if eligible else 0,
            "unregistered_pct": max(0, eligible - registered) / eligible * 100 if eligible else 0}


@router.get("", response_class=HTMLResponse)
def workspace(request: Request, interaction: int = 0, user: User = Depends(require_user),
              db: Session = Depends(get_db)):
    cfg = service.settings(db)
    runs = list(db.scalars(select(Run).where(Run.status != "superseded")
                           .order_by(Run.period_start.desc(), Run.id.desc()).limit(36)))
    recent_stmt = (select(AIInteraction)
                   .where(AIInteraction.capability == "draft_narratives")
                   .order_by(AIInteraction.created_at.desc()).limit(20))
    if not user.is_admin:
        recent_stmt = recent_stmt.where(AIInteraction.user_id == user.id)
    selected = db.get(AIInteraction, interaction) if interaction else None
    if selected and selected.capability != "draft_narratives":
        raise HTTPException(404, "That executive digest does not exist.")
    if selected and not user.is_admin and selected.user_id != user.id:
        raise HTTPException(403, "That AI result belongs to another user.")
    metrics = _executive_metrics(db, selected, user)
    return templates.TemplateResponse(request, "gst/ai.html", _context(
        user, settings=cfg,
        key_status=(anthropic_status(db) if cfg.provider == "anthropic" else openrouter_status(db)),
        runs=runs,
        interactions=list(db.scalars(recent_stmt)), selected=selected,
        selected_sections=response_sections(selected.response) if selected else [],
        selected_metrics=metrics))


@router.get("/controls", response_class=HTMLResponse)
def admin_controls(request: Request, user: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    """Keep provider credentials, model controls and usage visible only to administrators."""
    return templates.TemplateResponse(request, "admin/ai_controls.html", _context(
        user, settings=service.settings(db), key_status=openrouter_status(db),
        openrouter_status=openrouter_status(db), anthropic_status=anthropic_status(db),
        providers=service.PROVIDERS,
        finops=_finops(db, user), module="admin", nav="ai_controls",
        flash=request.session.pop("flash", None),
        api_test=request.session.pop("api_test", None)))


@router.get("/chat/config")
def chat_config(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Small, user-scoped bootstrap payload for the floating assistant."""
    cfg = service.settings(db)
    configured = service.api_key_configured(db)
    runs = list(db.scalars(select(Run).where(Run.status != "superseded")
                           .order_by(Run.period_start.desc(), Run.id.desc()).limit(36)))
    return {
        "available": bool(cfg.enabled and cfg.results_qa and configured),
        "enabled": bool(cfg.enabled and cfg.results_qa),
        "configured": configured,
        "provider": cfg.provider,
        "model": cfg.model,
        "runs": [{"id": run.id,
                  "label": (f"{run.display_assessment_year} → "
                            f"{run.company_name or 'Legacy company'} → "
                            f"{run.display_project} → {run.label} · {run.period_month}")}
                 for run in runs],
    }


@router.post("/chat", dependencies=[Depends(require_csrf)])
def chat_answer(request: Request, run_id: int = Form(0), source: str = Form("results"),
                question: str = Form(...),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Answer a grounded question without navigating away from the current workflow page."""
    question = question.strip()
    if not question:
        return JSONResponse({"ok": False, "message": "Enter a question about the exercise."},
                            status_code=400)
    if len(question) > 2000:
        return JSONResponse({"ok": False, "message": "Keep the question below 2,000 characters."},
                            status_code=400)
    if source not in {"results", "guide"}:
        return JSONResponse({"ok": False, "message": "Choose User guide or Calculation results."},
                            status_code=400)
    run = db.get(Run, run_id) if source == "results" and run_id else None
    if source == "results" and run_id and not run:
        return JSONResponse({"ok": False, "message": "The selected calculation no longer exists."},
                            status_code=404)
    try:
        if source == "guide":
            data, refs = service.guide_only_context(question)
        else:
            data, refs = service.question_context(db, question, run)
            data["answer_source"] = "calculation results only"
            data["portal_control_metrics"] = _executive_metrics(db, None, user, run=run)
        interaction = service.ask(db, user, "results_qa", run, question, data, refs)
        audit(db, user, "run_ai_chat", "ai_interaction", interaction.id,
              after={"capability": "results_qa", "source": source,
                     "run_id": run.id if run else None})
        db.commit()
    except HTTPException as exc:
        db.rollback()
        return JSONResponse({"ok": False, "message": str(exc.detail)}, status_code=exc.status_code)
    return {
        "ok": True,
        "source": source,
        "interaction_id": interaction.id,
        "scope": ("User guide" if source == "guide" else
                  (f"{run.display_assessment_year} → {run.company_name or 'Legacy company'} → "
                   f"{run.display_project} → {run.label} · {run.period_month}"
                   if run else "All active company runs")),
        "created_at": interaction.created_at.strftime("%d-%b-%Y %H:%M"),
        "sections": response_sections(interaction.response),
        "evidence_count": len(refs),
    }


@router.post("/settings", dependencies=[Depends(require_csrf)])
def update_settings(request: Request, enabled: str = Form(""),
                    explain_classification: str = Form(""), monthly_risk_summary: str = Form(""),
                    group_rectifications: str = Form(""), results_qa: str = Form(""),
                    creditor_suggestions: str = Form(""), draft_narratives: str = Form(""),
                    provider: str = Form("openrouter"),
                    model: str = Form(""),
                    openrouter_model: str = Form(""),
                    anthropic_model: str = Form(""),
                    max_tokens: int = Form(1800),
                    input_cost_per_million: float = Form(2.0),
                    output_cost_per_million: float = Form(10.0), monthly_budget_usd: float = Form(0),
                    user: User = Depends(require_admin), db: Session = Depends(get_db)):
    cfg = db.get(AISetting, 1)
    if not cfg:
        cfg = AISetting(id=1); db.add(cfg)
    if provider not in service.PROVIDERS:
        raise HTTPException(400, "Choose OpenRouter or Anthropic direct.")
    before = {name: getattr(cfg, name) for name in service.CAPABILITIES} | {
        "enabled": cfg.enabled, "provider": cfg.provider, "model": cfg.model}
    cfg.enabled = enabled == "1"
    # The simplified workspace exposes only grounded conversation and an
    # executive digest.  Legacy capability columns remain disabled.
    for name in service.CAPABILITIES:
        setattr(cfg, name, name in {"results_qa", "draft_narratives"} and cfg.enabled)
    cfg.provider = provider
    cfg.openrouter_model = (openrouter_model or model or service.DEFAULT_OPENROUTER_MODEL).strip()[:100]
    cfg.anthropic_model = (anthropic_model or service.DEFAULT_ANTHROPIC_MODEL).strip()[:100]
    cfg.model = service.active_model(cfg)
    cfg.max_tokens = min(4096, max(256, max_tokens))
    cfg.input_cost_per_million = max(0, input_cost_per_million)
    cfg.output_cost_per_million = max(0, output_cost_per_million)
    cfg.monthly_budget_usd = max(0, monthly_budget_usd)
    cfg.updated_by_id = user.id
    after = {name: getattr(cfg, name) for name in service.CAPABILITIES} | {
        "enabled": cfg.enabled, "provider": cfg.provider, "model": cfg.model}
    audit(db, user, "update_ai_settings", "ai_settings", 1, before=before, after=after,
          detail=(f"Provider {service.PROVIDERS[cfg.provider]}; model {cfg.model}; "
                  f"active API key configured={service.api_key_configured(db)}"))
    db.commit()
    request.session["flash"] = "Intelligent Insights settings saved. No calculation rules were changed."
    return RedirectResponse("/gst8020/ai/controls#settings", status_code=303)


@router.post("/api-key", dependencies=[Depends(require_csrf)])
def save_api_key(request: Request, api_key: str = Form(...), provider: str = Form("openrouter"),
                 user: User = Depends(require_admin), db: Session = Depends(get_db)):
    value = api_key.strip()
    if len(value) < 20 or any(ch.isspace() for ch in value):
        raise HTTPException(400, "Enter a complete AI provider API key without spaces.")
    if provider not in service.PROVIDERS:
        raise HTTPException(400, "Choose OpenRouter or Anthropic direct.")
    secret_name = ANTHROPIC_KEY if provider == "anthropic" else OPENROUTER_KEY
    row = set_secret(db, secret_name, value, user)
    audit(db, user, f"replace_{provider}_api_key", "app_secret", secret_name,
          detail=f"Encrypted key saved; fingerprint {row.fingerprint}. The key value was not logged.")
    db.commit()
    request.session["flash"] = (f"{service.PROVIDERS[provider]} API key saved securely. "
                                "Its value will not be displayed again.")
    return RedirectResponse("/gst8020/ai/controls#api-key", status_code=303)


@router.post("/api-key/remove", dependencies=[Depends(require_csrf)])
def remove_api_key(request: Request, provider: str = Form("openrouter"),
                   user: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    if provider not in service.PROVIDERS:
        raise HTTPException(400, "Choose OpenRouter or Anthropic direct.")
    secret_name = ANTHROPIC_KEY if provider == "anthropic" else OPENROUTER_KEY
    removed = delete_secret(db, secret_name)
    audit(db, user, f"remove_{provider}_api_key", "app_secret", secret_name,
          detail="Encrypted UI-managed key removed. No secret value was logged.")
    db.commit()
    label = service.PROVIDERS[provider]
    request.session["flash"] = (f"UI-managed {label} key removed." if removed else
                                f"No UI-managed {label} key was stored.")
    return RedirectResponse("/gst8020/ai/controls#api-key", status_code=303)


@router.get("/interactions/{interaction_id}/digest.pdf")
def download_digest(interaction_id: int, user: User = Depends(require_user),
                    db: Session = Depends(get_db)):
    interaction = db.get(AIInteraction, interaction_id)
    if not interaction or interaction.capability != "draft_narratives":
        raise HTTPException(404, "That executive digest does not exist.")
    if not user.is_admin and interaction.user_id != user.id:
        raise HTTPException(403, "That executive digest belongs to another user.")
    try:
        content = digest_pdf(interaction, organisation=ORG_NAME, generated_by=user.name,
                             metrics=_executive_metrics(db, interaction, user))
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    audit(db, user, "download_ai_digest_pdf", "ai_interaction", interaction.id,
          detail="Downloaded locally generated executive digest PDF")
    db.commit()
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="gst-80-20-executive-digest-{interaction.id}.pdf"',
        "Cache-Control": "no-store",
    })


@router.post("/test-connection", dependencies=[Depends(require_csrf)])
def test_api_connection(request: Request, provider: str = Form(""),
                        user: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    cfg = service.settings(db)
    selected_provider = provider or cfg.provider
    if selected_provider not in service.PROVIDERS:
        raise HTTPException(400, "Choose OpenRouter or Anthropic direct.")
    try:
        result = service.test_connection(db, user, selected_provider)
        request.session["api_test"] = {
            "ok": True,
            "message": (f"{result['provider_label']} connection successful "
                        f"using {result['model']}.")
        }
        audit(db, user, f"test_{selected_provider}_connection", "ai_settings", 1,
              detail=f"Successful synthetic connection test using {result['model']}")
    except service.AnthropicError as exc:
        message = str(exc).replace("OpenRouter", "AI provider")
        if "limit exceeded" in message.lower() or "$0.00 of $0.00" in message:
            message = ("The API key is valid, but its provider spending limit is $0.00. "
                       "Increase the key's limit or add provider credits, then test again.")
        request.session["api_test"] = {
            "ok": False,
            "message": f"AI connection failed: {message}",
        }
        audit(db, user, f"test_{selected_provider}_connection", "ai_settings", 1,
              detail=f"Connection test failed: {exc.kind}")
    db.commit()
    return RedirectResponse("/gst8020/ai/controls#api-key", status_code=303)


@router.post("/run", dependencies=[Depends(require_csrf)])
def run_capability(request: Request, capability: str = Form(...), run_id: int = Form(0),
                   row_id: int = Form(0), creditor_id: int = Form(0),
                   question: str = Form(""), user: User = Depends(require_user),
                   db: Session = Depends(get_db)):
    if capability not in service.CAPABILITIES:
        raise HTTPException(400, "Unknown AI capability.")
    run = db.get(Run, run_id) if run_id else None
    data, refs = {}, []
    default_question = service.CAPABILITIES[capability]
    if capability == "explain_classification":
        row = db.get(RunRow, row_id)
        if not row:
            raise HTTPException(404, "Choose a valid calculated row.")
        run = db.get(Run, row.run_id)
        data, refs = service.row_context(row)
        question = question or "Explain why this exact line has its stored classification and what evidence supports it."
    elif capability == "creditor_suggestions":
        creditor = db.get(Creditor, creditor_id)
        if not creditor:
            raise HTTPException(404, "Choose a creditor to review.")
        names = [x for (x,) in db.execute(select(Creditor.account_name)) if x and x != creditor.account_name]
        matches = difflib.get_close_matches(creditor.account_name, names, n=8, cutoff=.45)
        candidates = list(db.scalars(select(Creditor).where(Creditor.account_name.in_(matches)))) if matches else []
        data = {"target": {"id": creditor.id, "account_name": creditor.account_name,
                            "legal_name": creditor.legal_name, "gstin": creditor.gstin,
                            "pan": creditor.pan, "group": creditor.group_name},
                "deterministic_name_candidates": [{"id": x.id, "account_name": x.account_name,
                    "legal_name": x.legal_name, "gstin": x.gstin, "pan": x.pan} for x in candidates]}
        refs = [f"creditor:{creditor.id}"] + [f"creditor:{x.id}" for x in candidates]
        question = question or "Rank only the supplied candidates and suggest corrections, with evidence and uncertainty."
    else:
        if capability == "results_qa":
            if not question.strip():
                raise HTTPException(400, "Enter a question about the calculated results.")
            data, refs = service.question_context(db, question, run)
        elif run:
            data, refs = service.run_context(db, run, include_rows=False)
        elif capability == "draft_narratives":
            data, refs = service.portfolio_context(db, include_rows=False)
        else:
            raise HTTPException(404, "Choose a calculated month.")
        if capability == "group_rectifications":
            question = question or "Group open items by likely root cause and propose an ordered remediation plan."
        elif capability == "monthly_risk_summary":
            prior = db.scalar(select(Run).where(Run.status != "superseded",
                Run.period_start < run.period_start).order_by(Run.period_start.desc()))
            if prior:
                prior_data, prior_refs = service.run_context(db, prior)
                data["prior_month_comparison"] = prior_data
                refs.extend(prior_refs)
            question = question or "Summarise monthly movements, project concentration, compliance risks and actions."
        elif capability == "draft_narratives":
            question = question or ("Create an executive digest across the selected scope. Highlight "
                                    "company health, 80:20 outcomes, unresolved reviews, invoice coverage, "
                                    "material risks and next actions. Distinguish facts from judgement.")
    if capability in {"results_qa", "draft_narratives"}:
        data["portal_control_metrics"] = _executive_metrics(db, None, user, run=run)
    interaction = service.ask(db, user, capability, run, question or default_question, data, refs)
    audit(db, user, "run_ai_capability", "ai_interaction", interaction.id,
          after={"capability": capability, "run_id": run.id if run else None})
    db.commit()
    return RedirectResponse(f"/gst8020/ai?interaction={interaction.id}#result", status_code=303)


@router.post("/suggestions/{suggestion_id}", dependencies=[Depends(require_csrf)])
def review_suggestion(suggestion_id: int, request: Request, decision: str = Form(...),
                      note: str = Form(""), user: User = Depends(require_editor),
                      db: Session = Depends(get_db)):
    item = db.get(AISuggestion, suggestion_id)
    if not item or item.status != "pending":
        raise HTTPException(404, "That pending suggestion no longer exists.")
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "Choose approve or reject.")
    item.status, item.reviewed_by_id = decision, user.id
    item.reviewed_at = dt.datetime.now(dt.timezone.utc)
    if note.strip():
        item.rationale += f"\nHuman review note: {note.strip()[:500]}"
    audit(db, user, f"{decision}_ai_suggestion", "ai_suggestion", item.id,
          after={"decision": decision, "note": note.strip()[:500]},
          detail="Disposition only; no creditor master or calculation was changed automatically.")
    db.commit()
    request.session["flash"] = (f"Suggestion {decision}. This records the decision only; "
                                "apply verified master changes on Creditors & GSTIN.")
    return RedirectResponse("/gst8020/ai#suggestions", status_code=303)
