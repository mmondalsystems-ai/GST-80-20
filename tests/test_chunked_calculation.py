"""Exercise three staged workbooks through the normal calculation workflow."""
import html
import re
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.test_app_workflow import app, upload_payload, SessionLocal
from app.models import BackupTransfer, Run


def main():
    with TestClient(app) as client:
        csrf = html.unescape(re.search(r'name="csrf_token_value" value="([^"]+)"', client.get('/login').text).group(1))
        assert client.post('/login', data={'email': 'admin@test.local', 'password': 'GoldenTestPassword1',
            'csrf_token_value': csrf}, follow_redirects=False).status_code == 303
        fields = {'csrf_token_value': csrf, 'label': 'Chunked golden'}
        for key, (name, data) in upload_payload().items():
            token = client.post('/gst8020/new/upload/start', data={'csrf_token_value': csrf}).json()['token']
            for offset in range(0, len(data), 1_048_576):
                response = client.post('/gst8020/new/upload/chunk', data={'csrf_token_value': csrf,
                    'token': token, 'offset': offset}, files={'chunk': ('chunk', data[offset:offset + 1_048_576])})
                assert response.status_code == 200
            fields[key + '_token'], fields[key + '_name'] = token, name
        result = client.post('/gst8020/new', data=fields, follow_redirects=False)
        assert result.status_code == 303, result.text[:1000]
        with SessionLocal() as db:
            assert db.scalar(select(Run).where(Run.label == 'Chunked golden'))
            assert not list(db.scalars(select(BackupTransfer).where(BackupTransfer.kind == 'workbook')))
    print('PASS: staged workbook calculation and cleanup')


if __name__ == '__main__':
    main()
