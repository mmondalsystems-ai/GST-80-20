"""Golden staged calculation in a disposable Neon preview schema."""
import html
import os
from pathlib import Path
import re
import tempfile
import uuid
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def main():
    base = make_url(os.environ['TEST_DATABASE_URL'])
    engine = create_engine(base)
    schema = 'gst_calc_test_' + uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    app_engine = None
    try:
        os.environ.update(VERCEL='1', VAR_DIR=tempfile.mkdtemp(prefix='gst-cloud-calc-'),
            DATABASE_URL=base.update_query_dict({'options': f'-csearch_path={schema}'}).render_as_string(hide_password=False),
            SECRET_KEY='test-key-for-postgres-workflow-1234567890', SESSION_HTTPS_ONLY='1',
            BOOTSTRAP_ADMIN_EMAIL='admin@calc-test.invalid', BOOTSTRAP_ADMIN_PASSWORD='CalculationTestPassword123')
        from fastapi.testclient import TestClient
        from sqlalchemy import select, func
        from app.main import app, initialize_database
        from app.db import SessionLocal, engine as app_engine
        from app.models import Run, RunRow, Rectification
        initialize_database()
        with TestClient(app, base_url='https://testserver') as client:
            csrf = html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', client.get('/login').text).group(1))
            assert client.post('/login', data={'csrf_token_value': csrf, 'email': os.environ['BOOTSTRAP_ADMIN_EMAIL'],
                'password': os.environ['BOOTSTRAP_ADMIN_PASSWORD']}, follow_redirects=False).status_code == 303
            reference = Path(__file__).resolve().parents[1] / 'reference'
            fields = {'csrf_token_value': csrf, 'label': 'Cloud golden test'}
            for field, name in [('daybook', 'DayBookRegister.xlsx'), ('voucher', 'Search Voucher.xlsx'),
                                ('creditors', 'Creditors Details (1).xlsx')]:
                data = (reference / name).read_bytes()
                token = client.post('/gst8020/new/upload/start', data={'csrf_token_value': csrf}).json()['token']
                for offset in range(0, len(data), 1_048_576):
                    response = client.post('/gst8020/new/upload/chunk', data={'csrf_token_value': csrf,
                        'token': token, 'offset': offset}, files={'chunk': ('chunk', data[offset:offset + 1_048_576])})
                    assert response.status_code == 200
                fields[field + '_token'], fields[field + '_name'] = token, name
            result = client.post('/gst8020/new', data=fields, follow_redirects=False)
            assert result.status_code == 303, result.text[:1000]
            run_id = int(result.headers['location'].split('/')[-2])
            with SessionLocal() as db:
                assert db.scalar(select(func.count(RunRow.id)).where(RunRow.run_id == run_id)) == 1232
                assert db.scalar(select(func.count(Rectification.id)).where(Rectification.run_id == run_id)) == 20
            assert client.get(f'/gst8020/runs/{run_id}/review').status_code == 200
            assert client.get(f'/gst8020/runs/{run_id}/export.xlsx').status_code == 200
            assert client.post(f'/gst8020/runs/{run_id}/freeze', data={'csrf_token_value': csrf},
                               follow_redirects=False).status_code == 303
            with SessionLocal() as db:
                assert db.get(Run, run_id).status == 'frozen'
        print('PASS: Neon staged golden calculation, 1,232 rows, review, export and freeze')
    finally:
        if app_engine is not None:
            app_engine.dispose()
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


if __name__ == '__main__':
    main()
