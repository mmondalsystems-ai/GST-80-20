"""Exercise a deployed demo with fictitious workbooks, then hide the test run.

Requires GST_DEMO_URL and GST_DEMO_SECRETS_FILE. Never prints credentials.
"""
import datetime as dt
import html
import io
import os
import re
import uuid

import httpx
import openpyxl
from dotenv import dotenv_values


def workbook(headers, rows):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    result = io.BytesIO()
    book.save(result)
    return result.getvalue()


def main():
    credentials = dotenv_values(os.environ['GST_DEMO_SECRETS_FILE'])
    base = os.environ['GST_DEMO_URL'].rstrip('/')
    company = 'SYNTHETIC DEMO COMPANY'
    date = dt.date(2026, 7, 1)
    files = {
        'daybook': workbook(['Company_Name','Date','Voucher_Type','Voucher_No','Particulars','Fixed_Group_Name',
            'Parent_Group_Name','Debit','Credit','Bill_No','Bill_Date','Cost_Centre','Narration'],
            [[company,date,'Journal',1,'Professional expense','Current Assets','Other',100,0,'DEMO-1',date,'Demo Project','Synthetic']]),
        'voucher': workbook(['Company_Name','Voucher_Date','Voucher_No','Voucher_Type','Particulars','Debit_Amount','Credit_Amount','Status'],
            [[company,date,1,'Journal','Demo Vendor',0,100,'Approved']]),
        'creditors': workbook(['Company_Name','Account_Name','Group_Name','GSTIN'],
            [[company,'Demo Vendor','Sundry Creditors','']]),
    }
    with httpx.Client(base_url=base, timeout=180, follow_redirects=False) as client:
        page = client.get('/login')
        match = re.search(r'name="csrf_token_value" value="([^"]+)"', page.text)
        assert page.status_code == 200 and match
        csrf = html.unescape(match.group(1))
        login = client.post('/login', data={'email':credentials['BOOTSTRAP_ADMIN_EMAIL'],
            'password':credentials['BOOTSTRAP_ADMIN_PASSWORD'], 'csrf_token_value':csrf})
        assert login.status_code == 303
        fields = {'csrf_token_value':csrf,'assessment_year':'2027-2028','company_name':company,
                  'project_name':'All projects','label':'Synthetic verification ' + uuid.uuid4().hex[:8]}
        for field, data in files.items():
            started = client.post('/gst8020/new/upload/start', data={'csrf_token_value':csrf})
            assert started.status_code == 200
            token = started.json()['token']
            chunk = client.post('/gst8020/new/upload/chunk', data={'csrf_token_value':csrf,'token':token,'offset':0},
                                files={'chunk':('chunk',data)})
            assert chunk.status_code == 200
            fields[field + '_token'], fields[field + '_name'] = token, field + '.xlsx'
        result = client.post('/gst8020/new', data=fields)
        assert result.status_code == 303, f'calculation failed: HTTP {result.status_code}'
        review_url = result.headers['location']
        run_id = int(review_url.rstrip('/').split('/')[-2])
        assert client.get(review_url).status_code == 200
        assert client.get(f'/gst8020/runs/{run_id}/export.xlsx').status_code == 200
        assert client.post(f'/gst8020/runs/{run_id}/freeze',data={'csrf_token_value':csrf}).status_code == 303
        deleted = client.post(f'/gst8020/runs/{run_id}/delete', data={'csrf_token_value':csrf,
            'reason':'Remove synthetic verification data'})
        assert deleted.status_code == 303, f'test cleanup failed: HTTP {deleted.status_code}'
    print('PASS: deployed synthetic uploads, calculation, review, export, freeze and safety-backed cleanup')


if __name__ == '__main__':
    main()
