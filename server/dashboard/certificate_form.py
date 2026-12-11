"""Editable dispatch form and a separately archived receipt; no automatic signatures."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import escape
from urllib.parse import urlencode, parse_qs

from fastapi import HTTPException
from shipment_certificate import render_certificate as render_annex, h, stamp, KST

VERSION = 'biological-form-v1'
FIELDS = [
    ('product_name', '① 제품명', 'text', 160),
    ('quantity', '② 수량 (단위 포함)', 'text', 80),
    ('specification', '③ 규격 (용량·포장 단위)', 'text', 120),
    ('storage_method', '④ 저장방법', 'text', 160),
    ('manufacturer_name', '⑤ 제조·수입업자 상호', 'text', 160),
    ('manufacturer_address', '⑥ 제조·수입업자 주소', 'text', 240),
    ('lot_number', '⑦ 제조번호 (LOT)', 'text', 100),
    ('expiry_date', '⑧ 유효기간', 'date', 10),
    ('seller_name', '⑨ 판매(출하)자 상호', 'text', 160),
    ('seller_address', '⑩ 판매(출하)자 주소', 'text', 240),
    ('packaging', '⑪ 포장형태', 'text', 120),
    ('dispatched_at', '⑫ 발송일시 (KST)', 'datetime-local', 19),
    ('dispatch_temperature', '⑬ 출하 시 제품 온도 (℃)', 'number', 30),
    ('recipient_name', '⑭ 수령자 상호', 'text', 160),
    ('recipient_address', '⑮ 수령자 주소', 'text', 240),
]
RECEIPT_FIELDS = [
    ('receipt_temperature', '⑯ 수령 시 제품 온도 (℃)', 'number', 30),
    ('received_at', '⑰ 수령일시 (KST)', 'datetime-local', 19),
    ('confirmed_by', '수령 확인 내용을 입력한 사람', 'text', 80),
    ('receipt_note', '확인·정정 사유', 'text', 300),
]


def defaults(report):
    s = report['shipment']
    return dict(product_name=s.get('product_name') or '',
        storage_method=(f"{report['low']:g} ~ {report['high']:g} ℃" if report['limits_valid'] else ''))


def validate(values, fields=FIELDS, required=False):
    result = {}
    for key, label, kind, limit in fields:
        value = str(values.get(key, '')).strip()
        if len(value) > limit or any(ord(c) < 32 for c in value):
            raise HTTPException(400, label + ': 너무 길거나 사용할 수 없는 문자가 있습니다.')
        if required and key != 'receipt_note' and not value:
            raise HTTPException(400, label + ': 실제 확인한 값을 입력해주세요.')
        if value:
            try:
                if kind == 'number':
                    numeric = Decimal(value)
                    if not numeric.is_finite() or not Decimal('-273.15') <= numeric <= Decimal('1000'):
                        raise ValueError()
                    value = format(numeric.normalize(), 'f')
                elif kind == 'date':
                    value = date.fromisoformat(value).isoformat()
                elif kind == 'datetime-local':
                    parsed = datetime.fromisoformat(value)
                    if parsed.tzinfo is not None or parsed.year < 1900:
                        raise ValueError()
                    value = parsed.isoformat(timespec='seconds')
            except (ValueError, InvalidOperation, OverflowError):
                raise HTTPException(400, label + ': 입력 형식을 확인해주세요.') from None
        result[key] = value
    return result


async def read_form(request):
    if request.headers.get('content-type', '').split(';')[0].strip() != 'application/x-www-form-urlencoded':
        raise HTTPException(415, '증명서 입력 화면에서 전송해주세요.')
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 32768:
            raise HTTPException(413, '입력 내용이 너무 큽니다.')
        chunks.append(chunk)
    try:
        values = parse_qs(b''.join(chunks).decode('utf-8', errors='strict'), keep_blank_values=True, max_num_fields=32)
    except (ValueError, UnicodeError):
        raise HTTPException(400, '입력 내용을 읽을 수 없습니다.') from None
    if any(len(v) != 1 for v in values.values()):
        raise HTTPException(400, '같은 입력 항목을 여러 번 전송할 수 없습니다.')
    return {k: v[0] for k, v in values.items()}


def input_fields(fields, values, required=False):
    return ''.join(f'''<label>{escape(label)}<input name="{key}" type="{kind}"
        maxlength="{limit}" value="{escape(str(values.get(key, '')), quote=True)}"
        {'step="any" min="-273.15" max="1000"' if kind == 'number' else ''}
        {'step="1"' if kind == 'datetime-local' else ''}
        {'required' if required and key != 'receipt_note' else ''}></label>'''
        for key, label, kind, limit in fields)


def editor_page(report):
    sid = report['shipment']['shipment_id']
    action = '/api/certificate-previews?' + urlencode({'shipment_id': sid})
    # Legacy DB timestamps have no timezone: show them as references, never silently label KST.
    info = f"배송 {h(sid)} · 운송장 {h(report['shipment'].get('tracking_number'))} · DB 출발 시각 {stamp(report['shipment'].get('started_at'))} (시간대 미지정)"
    return page('출하증명서 정보 입력', f'''<p>{info}</p>
<p>첨부 양식의 항목을 확인해 입력하세요. DB에서 확인되는 제품명·허용 온도 범위만 미리 넣었습니다.
알 수 없는 항목은 비워 둘 수 있으며 미리보기에는 ‘미기입’으로 표시됩니다.</p>
<p class="verdict">⑬은 실제 제품 온도를 확인해 입력하세요. 센서의 공기 온도를 자동으로 대입하지 않습니다.
⑯·⑰은 수령 후 별도의 수령 확인본에서 기록합니다. 서명은 출력 후 직접 기입합니다.</p>
<form method="post" action="{escape(action, quote=True)}"><div class="edit-grid">{input_fields(FIELDS, defaults(report))}</div>
<button type="submit">입력 내용으로 미리보기 만들기</button></form>
<p>아직 공식 승인 양식이나 전자서명 기능이 아닙니다. 발행 전에 기재 내용과 기관 기준을 확인하세요.</p>''')


def page(title, body):
    return f'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><link rel="stylesheet" href="/dashboard/certificate.css"></head><body>
<main class="paper editor"><a href="/dashboard/#shipments">Dashboard로 이동</a><h1>{escape(title)}</h1>{body}</main></body></html>'''


def form_sheet(report, form):
    def value(key):
        v = form.get(key, '')
        if key == 'dispatched_at' and v:
            v = v.replace('T', ' ') + ' KST'
        if key == 'dispatch_temperature' and v:
            v += ' ℃'
        return escape(v or '미기입')
    def pair(a, b, la, lb):
        return f'<tr><td colspan="2"><b>{la}</b><div>{value(a)}</div></td><td colspan="2"><b>{lb}</b><div>{value(b)}</div></td></tr>'
    def full(label, key):
        return f'<tr><td colspan="4"><b>{label}</b><div>{value(key)}</div></td></tr>'
    table = pair('product_name','quantity','① 제품명','② 수량') + pair('specification','storage_method','③ 규격','④ 저장방법')
    table += '<tr><th colspan="4">제조·수입업자</th></tr>' + full('⑤ 상호','manufacturer_name') + full('⑥ 주소','manufacturer_address')
    table += pair('lot_number','expiry_date','⑦ 제조번호 (LOT)','⑧ 유효기간')
    table += '<tr><th colspan="4">판매(출하)자</th></tr>' + full('⑨ 상호','seller_name') + full('⑩ 주소','seller_address')
    table += pair('packaging','dispatched_at','⑪ 포장형태','⑫ 발송일시') + full('⑬ 출하 시 제품 온도','dispatch_temperature')
    table += '<tr><th colspan="4">수령자</th></tr>' + full('⑭ 상호','recipient_name') + full('⑮ 주소','recipient_address')
    table += '<tr><td colspan="2"><b>⑯ 수령 시 제품 온도</b><div><!--CC_RECEIPT_TEMP-->수령 후 기입<!--/CC_RECEIPT_TEMP--></div></td><td colspan="2"><b>⑰ 수령일시</b><div><!--CC_RECEIPT_TIME-->수령 후 기입<!--/CC_RECEIPT_TIME--></div></td></tr>'
    missing = [label.split(' ', 1)[-1] for key, label, _, _ in FIELDS if not form.get(key)]
    warning = '미기입: ' + ' · '.join(missing) if missing else '출하 입력 항목 기재 완료 · 실제 내용·서명·승인 여부는 별도 확인'
    return f'''<article class="paper formal-sheet"><p class="form-caption">첨부 양식 반영 · 프로젝트용 초안 · 기관 승인 및 전자서명 없음</p>
<h1>생물학적 제제등 출하증명서</h1><p class="document-meta">문서 번호 {h(report['document_id'])}<br>초안 발행 시각 {stamp(report['issued'])} KST</p>
<p class="shipment-reference">배송 ID {h(report['shipment']['shipment_id'])} · 운송장 {h(report['shipment'].get('tracking_number'))}</p>
<table class="official-form"><colgroup><col><col><col><col></colgroup><tbody>{table}</tbody></table>
<p class="form-warning">{escape(warning)}</p>
<p class="declaration">위 기재 내용과 별첨 온도 기록을 확인합니다. 이 문서는 첨부 양식을 반영한 프로젝트 초안으로,
법적 적합성·운송 적합 여부를 자동으로 보증하지 않습니다.</p>
<div class="form-signatures"><p>작성일: ______년 ____월 ____일</p><p>판매(출하)자: __________________ (서명 또는 인)</p><p>수령자: ________________________ (서명 또는 인)</p></div>
<p class="note">수령자 확인: <!--CC_RECEIPT_META-->미확인 · 수령 후 실제 제품 온도와 시각을 기록하고 서명을 확인하세요.<!--/CC_RECEIPT_META--></p>
<p class="note">제품 온도는 입력자가 확인한 값이며 자동 센서 온도 기록과 구별됩니다. 온도 기록·사용 장치·누락 관련 주의사항은 별첨 참조.</p></article>'''


def render_certificate(report):
    html = render_annex(report)
    html = html.replace('<main class="paper">', '<main class="paper annex">', 1)
    html = html.replace('<h1>출하증명서</h1>', '<h1>운송 온도 기록 · 별첨</h1>', 1)
    # Only the form sheet carries the issue marker after archival conversion.
    html = html.replace('초안 발행 시각 ', '측정 내용 기준 시각 ', 1)
    html = html.replace('<main class="paper annex">', form_sheet(report, report['form']) + '<main class="paper annex">', 1)
    html = html.replace('</nav>', '<!--CC_RECEIPT_ACTION--></nav>', 1)
    return html
