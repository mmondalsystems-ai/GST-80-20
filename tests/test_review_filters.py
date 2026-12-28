"""Review queue selection and decision forms use isolated test data."""
import datetime as dt
import html
import os
import re
import tempfile

os.environ["VAR_DIR"] = tempfile.mkdtemp(prefix="gst-review-filters-")
os.environ["BOOTSTRAP_ADMIN_EMAIL"] = "admin@review.test"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "ReviewPassword123"

from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.db import SessionLocal
from app.models import AuditLog, Rectification, Run, RunRow, User
from app.routers.gst8020 import RESOLUTIONS


def main():
    with TestClient(app) as client:
        page = client.get('/login')
        csrf = html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', page.text).group(1))
        assert client.post('/login', data={'email':'admin@review.test', 'password':'ReviewPassword123',
            'csrf_token_value':csrf}, follow_redirects=False).status_code == 303
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == 'admin@review.test'))
            runs = [Run(label=f'Calculation {i}', company_name=f'Company {i}', period_month='Aug-26',
                        period_start=dt.date(2026, 8, 1), financial_year='2026-2027',
                        status='draft', created_by_id=user.id) for i in range(26)]
            db.add_all(runs)
            db.flush()
            statuses = ['open', 'in_progress', *RESOLUTIONS]
            for i, status in enumerate(statuses):
                db.add(Rectification(run_id=runs[0 if i < 3 else 1].id,
                    voucher_id=f'REVIEW-{i}', ledger=f'Party {i}', status=status,
                    assigned_to_id=user.id if i % 2 == 0 else None))
            for voucher in ('REVIEW-0', 'REVIEW-0', 'REVIEW-1'):
                db.add(RunRow(run_id=runs[0].id, voucher_id=voucher, head='Test',
                    year='2026-2027', month='Aug-26', voucher_type='Journal', voucher_no=voucher,
                    eligibility='Eligible', gst_status='Unregistered'))
            db.commit()
            first_id, second_id, user_id = runs[0].id, runs[1].id, user.id
            item = db.scalar(select(Rectification).where(Rectification.voucher_id == 'REVIEW-0'))
            item_id = item.id
            second_item_id = db.scalar(select(Rectification.id).where(Rectification.voucher_id == 'REVIEW-1'))
            other_item_id = db.scalar(select(Rectification.id).where(Rectification.voucher_id == 'REVIEW-3'))
        for value in ('', None):
            params = {'status':'all'}
            if value is not None:
                params['run_id'] = value
            result = client.get('/gst8020/rectifications', params=params)
            assert result.status_code == 200 and all(f'REVIEW-{i}' in result.text for i in range(6))
            assert 'Calculation 0' in result.text and 'Calculation 25' in result.text
        for i, status in enumerate(statuses[2:], 2):
            result = client.get('/gst8020/rectifications', params={'status':status, 'run_id':''})
            assert result.status_code == 200 and f'REVIEW-{i}' in result.text
            assert all(f'REVIEW-{j}' not in result.text for j in range(6) if j != i)
        result = client.get('/gst8020/rectifications', params={'status':'open','run_id':first_id})
        assert 'REVIEW-0' in result.text and 'REVIEW-1' in result.text and 'REVIEW-3' not in result.text
        assert 'bulk-review-form' in result.text and 'select-all-review' in result.text
        calculation_review = client.get(f'/gst8020/runs/{first_id}/review')
        assert calculation_review.status_code == 200
        assert 'calculation-bulk-form' in calculation_review.text and 'Bulk decision' in calculation_review.text
        assert calculation_review.text.count('class="calculation-review-checkbox"') == 3
        assert f'data-review-ids="{item_id}"' in calculation_review.text
        result = client.get('/gst8020/rectifications', params={'status':'all','run_id':second_id,'mine':'1'})
        assert 'REVIEW-4' in result.text and 'REVIEW-3' not in result.text
        assert client.get('/gst8020/rectifications?run_id=bad').status_code == 422
        for status in statuses:
            response = client.post(f'/gst8020/rectifications/{item_id}', data={
                'csrf_token_value':csrf, 'status':status, 'assigned_to':str(user_id), 'note':'Checked'},
                follow_redirects=False)
            assert response.status_code == 303
            with SessionLocal() as db:
                item = db.get(Rectification, item_id)
                assert item.status == status and item.assigned_to_id == user_id
        response = client.post(f'/gst8020/rectifications/{item_id}', data={
            'csrf_token_value':csrf, 'status':'open', 'assigned_to':'', 'note':''}, follow_redirects=False)
        assert response.status_code == 303
        with SessionLocal() as db:
            assert db.get(Rectification, item_id).assigned_to_id is None
        bulk = client.post('/gst8020/rectifications/bulk', data={
            'csrf_token_value':csrf, 'item_ids':[str(item_id),str(second_item_id)],
            'status':'wont_fix','note':'Reviewed together',
            'return_to':f'/gst8020/runs/{first_id}/review'}, follow_redirects=False)
        assert bulk.status_code == 303
        assert bulk.headers['location'] == f'/gst8020/runs/{first_id}/review'
        with SessionLocal() as db:
            for ident in (item_id, second_item_id):
                item = db.get(Rectification, ident)
                assert item.status == 'wont_fix' and item.resolution_note == 'Reviewed together'
                assert item.resolved_by_id == user_id
            assert len(list(db.scalars(select(AuditLog).where(AuditLog.detail == 'Bulk review decision')))) == 2
        assert client.post('/gst8020/rectifications/bulk', data={
            'csrf_token_value':csrf,'status':'open'}, follow_redirects=False).status_code == 400
        # Freeze one calculation while its review remains open; mixed bulk updates are atomic.
        with SessionLocal() as db:
            db.get(Rectification, other_item_id).status = 'open'
            db.commit()
        assert 'Freeze with reviews open' in client.get(f'/gst8020/runs/{second_id}').text
        frozen = client.post(f'/gst8020/runs/{second_id}/freeze', data={'csrf_token_value':csrf},
                             follow_redirects=False)
        assert frozen.status_code == 303
        assert 'remain open and are locked' in client.get(f'/gst8020/runs/{second_id}').text
        assert client.post(f'/gst8020/rectifications/{other_item_id}', data={
            'csrf_token_value':csrf, 'status':'wont_fix', 'note':'must not save'},
            follow_redirects=False).status_code == 409
        assert client.post(f'/gst8020/runs/{second_id}/freeze', data={
            'csrf_token_value':csrf}, follow_redirects=False).status_code == 409
        assert 'calculation-bulk-form' not in client.get(f'/gst8020/runs/{second_id}/review').text
        with SessionLocal() as db:
            assert db.get(Rectification, other_item_id).status == 'open'
            entry = db.scalar(select(AuditLog).where(AuditLog.action == 'freeze_run'))
            assert '"open_reviews": 1' in entry.after
            assert entry.user_id == user_id
        mixed = client.post('/gst8020/rectifications/bulk', data={
            'csrf_token_value':csrf, 'item_ids':[str(item_id),str(other_item_id)],
            'status':'open','note':'should not apply'}, follow_redirects=False)
        assert mixed.status_code == 409
        with SessionLocal() as db:
            assert db.get(Rectification, item_id).status == 'wont_fix'
    print('PASS: review filters, calculation choices, decisions and assignment')


if __name__ == '__main__':
    main()
