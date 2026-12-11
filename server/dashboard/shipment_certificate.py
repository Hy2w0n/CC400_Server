"""Read-only shipment report: one DB snapshot, one shared set of plotted/statistical rows."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
import math
from uuid import uuid4

KST = timezone(timedelta(hours=9))
COLORS = ['#155e75', '#9a3412', '#6b21a8', '#166534', '#be123c', '#1d4ed8']


def finite(value):
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def load_certificate(connection_factory, shipment_id):
    with closing(connection_factory()) as conn:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute('''SELECT shipment_id, tracking_number, product_name, origin,
                destination, started_at, ended_at, min_temp, max_temp, status
                FROM shipment WHERE shipment_id = %s''', (shipment_id,))
            row = cur.fetchone()
            if row is None:
                return None
            shipment = dict(zip([c[0] for c in cur.description], row))
            cur.execute('''SELECT s.data_id, s.device_id, s.measured_at, s.received_at,
                s.temperature, s.sequence_no, d.serial_number,
                d.device_id IS NOT NULL AS device_registered
                FROM sensor_data s LEFT JOIN device d ON d.device_id = s.device_id
                WHERE s.shipment_id = %s
                ORDER BY s.device_id, s.measured_at NULLS LAST, s.data_id''', (shipment_id,))
            columns = [c[0] for c in cur.description]
            records = [dict(zip(columns, r)) for r in cur.fetchall()]
            cur.execute("SELECT to_regclass('public.ingest_record')")
            pending = untimed = 0
            if cur.fetchone()[0] is not None:
                cur.execute('''SELECT count(*), count(*) FILTER (WHERE NOT r.time_synced)
                    FROM public.ingest_record r JOIN public.ingest_batch b USING(ingest_batch_id)
                    WHERE b.shipment_id=%s AND r.sensor_data_id IS NULL''', (shipment_id,))
                pending, untimed = cur.fetchone()
    report = build_report(shipment, records)
    if pending:
        report['warnings'].append(f'이 배송에 연결된 수신 원본 중 {pending}개가 배송 조회에 미반영 상태입니다. 이 중 측정 시각 미확정 기록은 {untimed}개입니다. 해당 원본은 통계와 그래프에서 제외했으며 정상으로 판정하지 않습니다.')
    return report


def build_report(shipment, records):
    issued = datetime.now(KST)
    low, high = finite(shipment['min_temp']), finite(shipment['max_temp'])
    limits_valid = low is not None and high is not None and low <= high
    points, devices, warnings = [], {}, []
    outside_count = groups = duplicate_times = sequence_breaks = 0
    max_gap = None
    # Rows are ordered by device, measurement time, and stable record ID.
    for record in records:
        key = record['device_id']
        device = devices.setdefault(key, dict(device_id=key, serial_number=record['serial_number'],
            registered=record['device_registered'], total=0, count=0, start=None, end=None,
            previous=None, outside=False))
        device['total'] += 1
        temp = finite(record['temperature'])
        stamp = record['measured_at']
        if temp is None or not isinstance(stamp, datetime):
            device['outside'] = False
            device['previous'] = None
            continue
        point = dict(record, temperature=temp)
        points.append(point)
        device['count'] += 1
        device['start'] = stamp if device['start'] is None else min(device['start'], stamp)
        device['end'] = stamp if device['end'] is None else max(device['end'], stamp)
        previous = device['previous']
        if previous:
            gap = (stamp - previous['measured_at']).total_seconds()
            max_gap = gap if max_gap is None else max(max_gap, gap)
            duplicate_times += gap == 0
            if record['sequence_no'] != previous['sequence_no'] + 1:
                sequence_breaks += 1
        if limits_valid:
            outside = temp < low or temp > high
            outside_count += outside
            if outside and not device['outside']:
                groups += 1
            device['outside'] = outside
        device['previous'] = point
    temps = [p['temperature'] for p in points]
    stamps = [p['measured_at'] for p in points]
    start, end = shipment['started_at'], shipment['ended_at']
    before = sum(1 for p in points if start and p['measured_at'] < start)
    after = sum(1 for p in points if end and p['measured_at'] > end)
    if not records:
        warnings.append('배송에 연결된 측정 기록이 없습니다. 온도 상태와 운송 품질을 판단할 수 없습니다.')
    if len(points) < len(records):
        warnings.append(f'온도 또는 측정 시각이 유효하지 않은 {len(records)-len(points)}개 기록을 통계와 그래프에서 함께 제외했습니다.')
    if not limits_valid:
        warnings.append('허용 온도 범위가 없거나 잘못되어 온도 이탈을 판단할 수 없습니다.')
    if not start:
        warnings.append('출발 시각이 등록되지 않았습니다.')
    if not end:
        warnings.append('종료 시각이 등록되지 않아 배송 전 구간의 기록 완전성을 확인할 수 없습니다.')
    if start and end and end < start:
        warnings.append('종료 시각이 출발 시각보다 이릅니다. 배송 정보를 확인해주세요.')
    if before or after:
        warnings.append(f'배송 시각과 불일치: 출발 전 {before}개 · 종료 후 {after}개. 배송 ID에 연결되어 있어 통계와 그래프에 포함했습니다.')
    if any(not d['registered'] for d in devices.values()):
        warnings.append('측정 기록에 연결된 장치 중 장치 정보가 등록되지 않은 장치가 있습니다.')
    if duplicate_times:
        warnings.append(f'장치별 동일 측정 시각이 {duplicate_times}곳 있습니다. 중복 또는 측정 시각을 확인해주세요.')
    if sequence_breaks:
        warnings.append(f'장치별 연속번호가 이어지지 않는 구간이 {sequence_breaks}곳 있습니다. 재시작·재전송 규칙이 미정이므로 누락 개수로 확정하지 않습니다.')
    missing_received = sum(r['received_at'] is None for r in records)
    if missing_received:
        warnings.append(f'수신 시각이 없는 기록이 {missing_received}개 있습니다.')
    warnings.append('측정 주기·통신 단절 기준·측정 시각의 생성 규칙이 미정입니다. 데이터 누락과 통신 단절 여부 및 이탈 지속시간은 확인할 수 없습니다.')
    warnings.append('장치 배정 이력이 아직 없어, 사용 장치는 이 배송의 측정 기록에 등장한 장치 기준입니다. 다른 장치의 미수집 여부는 확인할 수 없습니다.')
    return dict(shipment=shipment, records=records, points=points, devices=list(devices.values()),
        document_id='DRAFT-' + issued.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8].upper(),
        issued=issued, low=low, high=high, limits_valid=limits_valid,
        count=len(points), total=len(records), minimum=min(temps) if temps else None,
        maximum=max(temps) if temps else None,
        average=math.fsum(t / len(temps) for t in temps) if temps else None,
        start=min(stamps) if stamps else None, end=max(stamps) if stamps else None,
        outside_count=outside_count if limits_valid and points else None,
        groups=groups if limits_valid and points else None, max_gap=max_gap, warnings=warnings)


def h(value):
    return escape('미등록' if value is None or value == '' else str(value), quote=True)


def stamp(value):
    return value.strftime('%Y-%m-%d %H:%M:%S') if value else '확인 불가'


def number(value, suffix=''):
    return '산정 불가' if value is None else f'{value:,.2f}'.rstrip('0').rstrip('.') + suffix


def graph(report):
    points = report['points']
    if not points:
        return '<p class="empty-chart">그래프에 표시할 유효한 측정 데이터가 없습니다.</p>'
    times = [p['measured_at'] for p in points]
    earliest, latest = min(times), max(times)
    span = (latest - earliest).total_seconds()
    values = [p['temperature'] for p in points]
    if report['limits_valid']:
        values.extend([report['low'], report['high']])
    bottom, top = min(values), max(values)
    pad = max((top-bottom)*.12, .5)
    bottom -= pad
    top += pad
    def x(t):
        return 390 if not span else 62 + (t-earliest).total_seconds()/span*650
    def y(v):
        return 205-(v-bottom)/(top-bottom)*175
    svg = ['<svg viewBox="0 0 760 255" role="img" aria-labelledby="graph-title"><title id="graph-title">선택한 배송의 장치별 측정 온도. 측정점을 시간순으로 연결한 선은 추세 참고용입니다.</title>']
    for i in range(5):
        value = bottom+(top-bottom)*i/4
        py = y(value)
        svg.append(f'<path d="M62 {py:.2f} H712" stroke="#dbe3eb"/><text x="53" y="{py+4:.2f}" text-anchor="end">{value:.1f}</text>')
    if report['limits_valid']:
        for value in [report['low'],report['high']]:
            py = y(value)
            svg.append(f'<path d="M62 {py:.2f} H712" stroke="#64748b" stroke-dasharray="5 4"/><text x="715" y="{py+4:.2f}">{value:g}</text>')
    svg.append('<text x="16" y="15">℃</text>')
    colors = {d['device_id']: COLORS[i % len(COLORS)] for i,d in enumerate(report['devices'])}
    # Connect only the same device, in measurement-time order. Keep all plotted
    # samples and statistics unchanged; the line is a visual guide, not a new sample.
    by_device = {}
    for point in points:
        by_device.setdefault(point['device_id'], []).append(point)
    for device_id, samples in by_device.items():
        samples = sorted(samples, key=lambda p: p['measured_at'])
        if len(samples) < 2:
            continue
        coordinates = ' '.join(f"{x(p['measured_at']):.2f},{y(p['temperature']):.2f}" for p in samples)
        svg.append(f'<polyline points="{coordinates}" fill="none" stroke="{colors[device_id]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"><title>{h(device_id)} · 측정 시각 순 연결선 (추세 참고용)</title></polyline>')
    for p in points:
        px, py = x(p['measured_at']), y(p['temperature'])
        outside = report['limits_valid'] and (p['temperature'] < report['low'] or p['temperature'] > report['high'])
        svg.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="{4.5 if outside else 3}" fill="{colors[p["device_id"]]}" stroke="{"#b91c1c" if outside else "white"}" stroke-width="{2 if outside else 1}"><title>{h(p["device_id"])} · {stamp(p["measured_at"])} · {p["temperature"]:g} ℃</title></circle>')
    svg.append(f'<text x="62" y="232">{stamp(earliest)}</text><text x="712" y="250" text-anchor="end">{stamp(latest)}</text></svg>')
    svg.append('<div class="legend">' + ''.join(f'<span><i style="background:{colors[d["device_id"]]}"></i>{h(d["device_id"])}</span>' for d in report['devices']) + '</div>')
    return ''.join(svg)


def render_certificate(r):
    s = r['shipment']
    fields = [('배송 ID',s['shipment_id']),('운송장 번호',s['tracking_number']),
        ('제품명',s['product_name']),('운송 상태',s['status']),('출발지',s['origin']),('도착지',s['destination']),
        ('출발 시각',stamp(s['started_at'])),('종료 시각',stamp(s['ended_at']))]
    field_html = ''.join(f'<div><dt>{h(k)}</dt><dd>{h(v)}</dd></div>' for k,v in fields)
    devices = ''.join(f'<tr><td>{h(d["device_id"])}</td><td>{h(d["serial_number"])}</td><td>{stamp(d["start"])}<br>~ {stamp(d["end"])}</td><td>{d["count"]} / {d["total"]}</td></tr>' for d in r['devices'])
    limits = number(r['low'],' ℃')+' ~ '+number(r['high'],' ℃') if r['limits_valid'] else '확인 불가'
    metrics = [('최저 온도',number(r['minimum'],' ℃')),('최고 온도',number(r['maximum'],' ℃')),
        ('평균 온도 · 산술평균',number(r['average'],' ℃')),('이탈 측정 기록',number(r['outside_count'],'개')),
        ('이탈 횟수 · 연속 기록 묶음¹',number(r['groups'],'회')),('이탈 지속시간','산정 보류²')]
    stats = ''.join(f'<div><dt>{h(k)}</dt><dd>{h(v)}</dd></div>' for k,v in metrics)
    issues = ''.join(f'<li>{h(w)}</li>' for w in r['warnings'])
    return f'''<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>출하증명서 초안 · {h(s['shipment_id'])} · {h(r['document_id'])}</title>
<link rel="stylesheet" href="/dashboard/certificate.css"></head>
<body><nav class="toolbar" aria-label="증명서 작업"><a href="/dashboard/#shipments">Dashboard로 이동</a>
<button type="button" id="print-certificate">인쇄 / PDF 저장</button>
<p>인쇄 대상에서 프린터 또는 ‘PDF로 저장’을 선택하세요. 용지 A4 · 배율 기본값을 권장합니다.</p></nav>
<main class="paper"><header><p class="eyebrow">COLD CHAIN · SHIPMENT REPORT</p>
<div class="title-row"><h1>출하증명서</h1><span class="draft">프로젝트용 초안</span></div>
<p class="document-meta">문서 번호 {h(r['document_id'])}<br>초안 발행 시각 {stamp(r['issued'])} KST</p>
<p class="verdict">확인 필요 · 운송 적합 여부 미판정</p></header>
<section><h2>01 · 배송 정보</h2><dl class="details">{field_html}</dl></section>
<section><h2>02 · 측정 범위와 사용 장치</h2>
<p>대상: 배송 ID <strong>{h(s['shipment_id'])}</strong>에 연결된 전체 {r['total']}개 기록 중 유효한 {r['count']}개.
목록의 날짜 필터는 적용하지 않습니다. 통계와 그래프는 동일한 유효 기록을 사용합니다.</p>
<p>측정 기간: <strong>{stamp(r['start'])} ~ {stamp(r['end'])}</strong><br>
측정·배송 시각은 DB에 저장된 시각 그대로이며 시간대 정보가 없습니다. 발행 시각만 KST로 표시합니다.</p>
<table><thead><tr><th scope="col">장치 ID</th><th scope="col">시리얼 번호</th><th scope="col">측정 기간</th><th scope="col">유효 / 전체</th></tr></thead>
<tbody>{devices or '<tr><td colspan="4">측정 기록에서 확인된 장치가 없습니다.</td></tr>'}</tbody></table></section>
<section><h2>03 · 온도 요약</h2><p>허용 온도 범위: <strong>{h(limits)}</strong> · 범위의 양 끝값 포함</p>
<dl class="metrics">{stats}</dl>
<p class="note">¹ 장치별로 시간순의 연속된 이탈 기록을 한 묶음으로 세는 참고값입니다. 장치 간 합계이며 실제 이탈 사건 횟수로 확정하지 않습니다.<br>
² 측정 사이의 온도와 통신 단절 구간을 알 수 없어 지속시간을 산정하지 않습니다. 0분을 의미하지 않습니다.</p></section>
<section class="chart-section"><h2>04 · 온도 그래프</h2>{graph(r)}
<p class="note">점: 유효 측정 기록 · 실선: 같은 장치의 측정점을 시간순으로 연결한 추세 참고선 · 점선: 허용 범위 · 붉은 테두리: 이탈 기록. 연결선은 측정 사이의 실제 온도를 뜻하지 않으며, 빈 구간의 정상 여부나 통신 단절을 판단하는 근거가 아닙니다.<br>
장치별 인접 유효 기록의 최대 시간 간격: {number(None if r['max_gap'] is None else r['max_gap']/60, '분')} (통신 단절 확정값이 아님)</p></section>
<section><h2>05 · 확인이 필요한 사항</h2><ul class="issues">{issues}</ul></section>
<section class="signatures"><h2>06 · 작성·확인</h2><div class="sign-grid"><p>작성자: __________________<br>작성일: __________________<br>서명: ____________________</p><p>확인자: __________________<br>확인일: __________________<br>서명: ____________________</p></div></section>
<footer><p>기관의 공식 증명서가 아닙니다. 공식 양식·승인 기준·서명 권한·문서 보관 정책은 기관 확인 후 적용해야 합니다.</p>
<p>이 미리보기는 조회 시점의 내용을 유지합니다. 새로 열거나 새로고침하면 최신 데이터와 새 문서 번호로 다시 작성됩니다. 발행 원본은 서버에 보존하지 않으므로 필요한 초안은 PDF로 저장하세요.</p>
<p>계산 기준: 초안 v2 · 배송 연결 전체 기록 · 유효 온도 산술평균 · 승인 및 전자서명 없음</p></footer></main>
<script>document.getElementById('print-certificate').addEventListener('click', () => window.print());</script>
</body></html>'''
