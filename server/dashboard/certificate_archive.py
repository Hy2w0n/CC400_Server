"""Store complete HTML/CSS/SVG snapshots; issue once, reprint without querying live data."""
from contextlib import closing
from datetime import datetime
from functools import wraps
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4
import logging
import inspect
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from psycopg2 import Error as DatabaseError
from psycopg2.extras import RealDictCursor
from psycopg2.extras import Json
from starlette.concurrency import run_in_threadpool

from database import get_connection
from shipment_certificate import load_certificate, KST
from certificate_form import (render_certificate, editor_page, read_form, validate,
    defaults, page, input_fields, RECEIPT_FIELDS, VERSION)

router = APIRouter(tags=['출하증명서'])
logger = logging.getLogger(__name__)
ISSUE_MARKER = '<!--CC_ISSUED_AT-->'
HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}


def digest(content):
    return sha256(content.encode('utf-8')).hexdigest()


def checked(content, expected):
    if not content or digest(content) != expected:
        raise HTTPException(409, '저장된 증명서의 무결성을 확인할 수 없습니다. 백업과 저장 상태를 확인해주세요.')
    return content


def database_errors(fn):
    if inspect.iscoroutinefunction(fn):
        @wraps(fn)
        async def async_guarded(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except DatabaseError as error:
                logger.error('Certificate operation failed (%s)', type(error).__name__)
                raise HTTPException(503, '증명서 저장 상태를 확인할 수 없습니다. 발행·수령 확인 이력을 확인한 뒤 다시 시도해주세요.') from None
        return async_guarded
    @wraps(fn)
    def guarded(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except DatabaseError as error:
            logger.error('Certificate archive operation failed (%s)', type(error).__name__)
            raise HTTPException(503, '증명서 보관 DB에 연결할 수 없습니다. 저장 성공 여부를 발행 이력에서 확인한 뒤 다시 시도해주세요.') from None
    return guarded


def same_origin(request):
    # State-changing forms must originate from this Dashboard, not an unrelated site.
    if request.headers.get('origin', '').rstrip('/') != str(request.base_url).rstrip('/'):
        raise HTTPException(403, 'FastAPI Dashboard에서 증명서를 발행해주세요.')


def make_snapshot(report, certificate_id, css):
    report = dict(report, document_id='CC-' + str(certificate_id).upper())
    html = render_certificate(report)
    old_css = '<link rel="stylesheet" href="/dashboard/certificate.css">'
    if old_css not in html or '</style' in css.lower():
        raise RuntimeError('Certificate template must be reviewed before archiving')
    html = html.replace(old_css, '<style>' + css + '</style>', 1)
    meta = '초안 발행 시각 ' + report['issued'].strftime('%Y-%m-%d %H:%M:%S') + ' KST'
    html = html.replace(meta, '내용 기준 시각 ' + report['issued'].strftime('%Y-%m-%d %H:%M:%S') + ' KST<br>' + ISSUE_MARKER, 1)
    old_note = '이 미리보기는 조회 시점의 내용을 유지합니다. 새로 열거나 새로고침하면 최신 데이터와 새 문서 번호로 다시 작성됩니다. 발행 원본은 서버에 보존하지 않으므로 필요한 초안은 PDF로 저장하세요.'
    if old_note not in html:
        raise RuntimeError('Certificate archive footer requires review')
    html = html.replace(old_note, '내용 기준 시각의 배송·측정 기록, 그래프, 인쇄 서식을 보관합니다. 발행 후 다시 출력해도 최신 데이터로 재계산하지 않습니다. 수정이 필요하면 새 문서를 발행하고 기존 문서는 유지합니다. 서명란은 출력 후 기입하며 전자서명은 포함하지 않습니다.', 1)
    html = html.replace('발행 시각만 KST로 표시합니다.', '내용 기준·발행 시각만 KST로 표시합니다.', 1)
    assert html.count(ISSUE_MARKER) == 1
    return report['document_id'], html


def prepare(connection_factory, shipment_id, css, form_values=None):
    report = load_certificate(connection_factory, shipment_id)
    if report is None:
        raise HTTPException(404, '해당 배송을 찾을 수 없습니다.')
    report['form'] = validate(defaults(report) if form_values is None else form_values)
    certificate_id = uuid4()
    number, html = make_snapshot(report, certificate_id, css)
    with closing(connection_factory()) as conn, conn:
        with conn.cursor() as cur:
            cur.execute('''INSERT INTO public.shipment_certificate
                (certificate_id, document_number, shipment_id, captured_at, preview_html, preview_sha256, template_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                (str(certificate_id), number, shipment_id, report['issued'], html, digest(html), VERSION))
            cur.execute('''INSERT INTO public.shipment_certificate_form(certificate_id,form_data,template_version)
                VALUES (%s,%s,%s)''', (str(certificate_id), Json(report['form']), VERSION))
    return str(certificate_id)


def read_document(connection_factory, certificate_id):
    with closing(connection_factory()) as conn:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM public.shipment_certificate WHERE certificate_id=%s', (str(certificate_id),))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, '보관된 증명서를 찾을 수 없습니다.')
    return row


def issue(connection_factory, certificate_id):
    with closing(connection_factory()) as conn, conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Serialize double clicks and retries. No operating shipment/sensor data is reread.
            cur.execute('SELECT * FROM public.shipment_certificate WHERE certificate_id=%s FOR UPDATE', (str(certificate_id),))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(404, '발행할 미리보기를 찾을 수 없습니다.')
            if row['issued_at'] is not None:
                checked(row['archived_html'], row['archived_sha256'])
                return
            html = checked(row['preview_html'], row['preview_sha256'])
            if html.count(ISSUE_MARKER) != 1:
                raise HTTPException(409, '증명서 형식을 확인할 수 없어 발행하지 않았습니다.')
            now = datetime.now(KST)
            html = html.replace(ISSUE_MARKER, '발행 시각 ' + now.strftime('%Y-%m-%d %H:%M:%S') + ' KST · 저장된 발행본', 1)
            html = html.replace('<!--CC_RECEIPT_ACTION-->',
                f'<a href="/dashboard/certificates/{certificate_id}/receipt">수령 확인 입력 · 확인본 이력</a>', 1)
            cur.execute('''UPDATE public.shipment_certificate SET issued_at=%s,
                archived_html=%s, archived_sha256=%s WHERE certificate_id=%s AND issued_at IS NULL''',
                (now, html, digest(html), str(certificate_id)))


def document_page(row):
    if row['issued_at'] is not None:
        # Return stored bytes, not a new render; current CSS/template/DB cannot change the document.
        return checked(row['archived_html'], row['archived_sha256'])
    html = checked(row['preview_html'], row['preview_sha256'])
    html = html.replace(ISSUE_MARKER, '미발행 · 내용을 확인한 뒤 발행하여 저장하세요.', 1)
    form = f'''<form method="post" action="/api/certificates/{row['certificate_id']}/issue">
<button type="submit" id="issue-certificate">발행하여 저장</button></form>
<p>현재 보이는 내용으로 저장합니다. 최신 기록을 반영하려면 Dashboard에서 새 미리보기를 만드세요.</p>'''
    return html.replace('<p>인쇄 대상에서', form + '<p>인쇄 대상에서', 1)


@router.post('/api/certificate-previews', include_in_schema=False)
@database_errors
async def prepare_route(request: Request, shipment_id: str = Query(min_length=1, max_length=100)):
    same_origin(request)
    values = await read_form(request)
    try:
        css = (Path(__file__).resolve().parent / 'certificate.css').read_text(encoding='utf-8')
    except OSError:
        raise HTTPException(503, '인쇄 서식을 읽지 못해 미리보기를 저장하지 않았습니다.') from None
    cid = await run_in_threadpool(prepare, get_connection, shipment_id, css, values)
    return RedirectResponse('/dashboard/certificates/' + cid, status_code=303)


@router.post('/api/certificates/{certificate_id}/issue', include_in_schema=False)
@database_errors
def issue_route(certificate_id: UUID, request: Request):
    same_origin(request)
    issue(get_connection, certificate_id)
    return RedirectResponse('/dashboard/certificates/' + str(certificate_id), status_code=303)


@router.get('/dashboard/certificates/{certificate_id}', response_class=HTMLResponse, include_in_schema=False)
@database_errors
def document_route(certificate_id: UUID):
    return HTMLResponse(document_page(read_document(get_connection, certificate_id)), headers=HEADERS)


@router.get('/api/certificates', summary='배송별 발행 증명서 이력')
@database_errors
def history_route(shipment_id: str = Query(min_length=1, max_length=100), page: int = Query(1, ge=1)):
    with closing(get_connection()) as conn:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT count(*) AS count FROM public.shipment_certificate WHERE shipment_id=%s AND issued_at IS NOT NULL', (shipment_id,))
            total = cur.fetchone()['count']
            cur.execute('''SELECT certificate_id,document_number,captured_at,issued_at FROM public.shipment_certificate
                WHERE shipment_id=%s AND issued_at IS NOT NULL ORDER BY issued_at DESC,certificate_id DESC LIMIT 10 OFFSET %s''', (shipment_id,(page-1)*10))
            items=[dict(id=str(r['certificate_id']), document_number=r['document_number'],
                        captured_at=r['captured_at'].isoformat(), issued_at=r['issued_at'].isoformat()) for r in cur.fetchall()]
    return JSONResponse(dict(items=items,total=total,page=page,has_next=page*10<total),headers={'Cache-Control':'no-store'})


def receipt_documents(connection_factory, certificate_id):
    with closing(connection_factory()) as conn:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('''SELECT receipt_id,recorded_at,received_at FROM public.shipment_certificate_receipt
                WHERE certificate_id=%s ORDER BY recorded_at DESC,receipt_id''', (str(certificate_id),))
            return cur.fetchall()


@router.get('/dashboard/certificates/{certificate_id}/receipt', response_class=HTMLResponse, include_in_schema=False)
@database_errors
def receipt_form_route(certificate_id: UUID):
    row = read_document(get_connection, certificate_id)
    if row['issued_at'] is None:
        raise HTTPException(409, '먼저 출하증명서를 발행하여 저장해주세요.')
    original = checked(row['archived_html'], row['archived_sha256'])
    if '<!--CC_RECEIPT_TEMP-->' not in original:
        return HTMLResponse(page('이전 양식의 발행본', '<p>기존 발행본은 그대로 보존했습니다. 수령 확인 항목이 있는 새 양식은 Dashboard에서 새로 발행해주세요.</p>'), headers=HEADERS)
    history = receipt_documents(get_connection, certificate_id)
    links = ''.join(f'<li><a href="/dashboard/certificate-receipts/{r["receipt_id"]}">{r["recorded_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M:%S")} KST · 저장된 수령 확인본 열기</a></li>' for r in history)
    token = str(uuid4())
    body = f'''<p>출하 원본 {escape(row['document_number'])}</p>
<p><a href="/dashboard/certificates/{certificate_id}">저장된 출하 원본 열기</a></p>
<p>실제 수령 확인 내용을 입력하세요. 출하 원본과 별첨 통계·그래프는 유지하고 별도의 확인본을 저장합니다.
입력자 이름은 서명을 대신하지 않습니다. 서명·날인은 출력 후 직접 받으세요.</p>
<form method="post" action="/api/certificates/{certificate_id}/receipt"><input type="hidden" name="receipt_id" value="{token}">
<div class="edit-grid">{input_fields(RECEIPT_FIELDS, {}, required=True)}</div><button type="submit">수령 확인본 저장</button></form>
<h2>수령 확인본 이력</h2><p>정정 시 사유를 적고 새 확인본을 추가하세요. 기존 확인본은 유지합니다.</p><ul>{links or '<li>저장된 수령 확인본이 없습니다.</li>'}</ul>'''
    return HTMLResponse(page('수령 확인 입력 · 이력', body), headers=HEADERS)


def save_receipt(connection_factory, certificate_id, receipt_id, values):
    values = validate(values, RECEIPT_FIELDS, required=True)
    received = datetime.fromisoformat(values['received_at']).replace(tzinfo=KST)
    now = datetime.now(KST)
    if received > now:
        raise HTTPException(400, '수령일시는 현재 시각 이후일 수 없습니다.')
    with closing(connection_factory()) as conn, conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM public.shipment_certificate WHERE certificate_id=%s FOR UPDATE', (str(certificate_id),))
            original = cur.fetchone()
            if original is None:
                raise HTTPException(404, '출하 원본을 찾을 수 없습니다.')
            if original['issued_at'] is None:
                raise HTTPException(409, '출하증명서를 먼저 발행하여 저장해주세요.')
            cur.execute('SELECT * FROM public.shipment_certificate_receipt WHERE receipt_id=%s', (str(receipt_id),))
            existing = cur.fetchone()
            if existing:
                if str(existing['certificate_id']) != str(certificate_id) or existing['form_data'] != values:
                    raise HTTPException(409, '이미 저장한 요청의 내용이 다릅니다. 수령 확인 입력 화면을 새로 여세요.')
                checked(existing['archived_html'], existing['archived_sha256'])
                return str(receipt_id)
            cur.execute('SELECT form_data FROM public.shipment_certificate_form WHERE certificate_id=%s', (str(certificate_id),))
            form_row = cur.fetchone()
            dispatched = form_row['form_data'].get('dispatched_at') if form_row else None
            if dispatched and received < datetime.fromisoformat(dispatched).replace(tzinfo=KST):
                raise HTTPException(400, '수령일시는 출하증명서에 기입한 발송일시보다 이를 수 없습니다.')
            html = checked(original['archived_html'], original['archived_sha256'])
            # An independently frozen copy, generated only from the issued source, never from live sensors.
            for name, content in [
                ('TEMP', escape(values['receipt_temperature']) + ' ℃'),
                ('TIME', received.strftime('%Y-%m-%d %H:%M:%S') + ' KST'),
                ('META', '수령 확인본 ' + str(receipt_id) + '<br>기록 시각 ' + now.strftime('%Y-%m-%d %H:%M:%S') + ' KST · 입력자 ' + escape(values['confirmed_by']) + ' (전자서명 아님)<br>확인·정정 사유: ' + escape(values['receipt_note'] or '없음'))]:
                start, end = '<!--CC_RECEIPT_' + name + '-->', '<!--/CC_RECEIPT_' + name + '-->'
                if html.count(start) != 1 or html.count(end) != 1:
                    raise HTTPException(409, '수령 확인을 지원하지 않는 이전 양식입니다. 출하 원본은 유지했습니다.')
                before, rest = html.split(start, 1)
                _, after = rest.split(end, 1)
                html = before + content + after
            html = html.replace('기관 승인 및 전자서명 없음', '수령 확인본 · 기관 승인 및 전자서명 없음', 1)
            html = html.replace('<!--CC_ISSUED_AT-->', '', 1)
            cur.execute('''INSERT INTO public.shipment_certificate_receipt
                (receipt_id,certificate_id,recorded_at,received_at,form_data,archived_html,archived_sha256)
                VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                (str(receipt_id), str(certificate_id), now, received, Json(values), html, digest(html)))
    return str(receipt_id)


@router.post('/api/certificates/{certificate_id}/receipt', include_in_schema=False)
@database_errors
async def receipt_save_route(certificate_id: UUID, request: Request):
    same_origin(request)
    values = await read_form(request)
    try:
        token = UUID(values.pop('receipt_id', ''))
    except ValueError:
        raise HTTPException(400, '수령 확인 입력 화면을 새로 열어주세요.') from None
    rid = await run_in_threadpool(save_receipt, get_connection, certificate_id, token, values)
    return RedirectResponse('/dashboard/certificate-receipts/' + rid, status_code=303)


@router.get('/dashboard/certificate-receipts/{receipt_id}', response_class=HTMLResponse, include_in_schema=False)
@database_errors
def receipt_document_route(receipt_id: UUID):
    with closing(get_connection()) as conn:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT archived_html,archived_sha256 FROM public.shipment_certificate_receipt WHERE receipt_id=%s', (str(receipt_id),))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, '저장된 수령 확인본을 찾을 수 없습니다.')
    return HTMLResponse(checked(row['archived_html'], row['archived_sha256']), headers=HEADERS)
