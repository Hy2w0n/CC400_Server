"""Private Unix-socket service that shares the SSH release validation."""

from contextlib import closing
import json
import logging
import os
from pathlib import Path
import socketserver
import stat

import psycopg2
from psycopg2.extras import RealDictCursor

from database import get_connection
from logger_reuse_core import check_assignment
from shipment_logger_release import REQUEST_LIMIT, ReleaseCheck, ReleaseConfirmation, validate_shipment_id


logger = logging.getLogger('logger_release')


def assignment_context(shipment_id, cmd_id):
    with closing(get_connection()) as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute("SET LOCAL statement_timeout='8s'")
        cursor.execute("""SELECT c.hub_id,c.node_id,c.invoice_no,c.closed_at,
            s.ended_at,a.request_id IS NOT NULL AS manual_arrival
            FROM public.shipment_hub_command c JOIN public.shipment s USING (shipment_id)
            LEFT JOIN public.shipment_arrival a USING (shipment_id)
            WHERE c.shipment_id=%s AND c.cmd_id=%s""", (shipment_id, cmd_id))
        return cursor.fetchone()


def release(shipment_id, body):
    cmd_id = str(body.cmd_id)
    context = assignment_context(shipment_id, cmd_id)
    if context is None:
        return 404, {'detail': '이 송장에서 해당 로거 배정을 찾을 수 없습니다.'}
    confirmation = getattr(body, 'confirmation', None)
    if confirmation is not None and confirmation != context['invoice_no']:
        return 409, {'detail': '확인란에 이 송장의 운송장 번호를 입력해 주세요.'}
    if context['closed_at'] is not None:
        return 200, {'already_closed': True}

    command = dict(hub=context['hub_id'], node=context['node_id'], shipment=shipment_id,
                   ended=str(context['ended_at']), manual_arrival=context['manual_arrival'],
                   final_seq=body.final_seq, zero_records=body.zero_records, expected_cmd=cmd_id, apply=confirmation is not None,
                   confirm=confirmation)
    with closing(psycopg2.connect(os.environ['DB_DSN'], connect_timeout=5)) as connection:
        with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
            result = check_assignment(cursor, command)

    if result.get('cmd_id') != cmd_id:
        latest = assignment_context(shipment_id, cmd_id)
        if latest is not None and latest['closed_at'] is not None:
            return 200, {'already_closed': True}
        return 409, {'detail': '배정이 바뀌었습니다. 송장 상세를 새로고침해 주세요.'}

    if result['released']:
        logger.info('Closed logger assignment %s for shipment %s, hub %s, logger %s, end sequence %s, evidence %s',
                    cmd_id, shipment_id, context['hub_id'], context['node_id'], result['last_sequence'],
                    'zero_records_hub_closure' if body.zero_records else body.evidence or 'live_hub_status')
    return (409 if confirmation is not None and not result['released'] else 200), result


class ReleaseHandler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            raw = self.rfile.readline(REQUEST_LIMIT + 1)
            if not raw.endswith(b'\n') or len(raw) > REQUEST_LIMIT:
                raise ValueError('Invalid request size')
            request = json.loads(raw)
            if set(request) != {'shipment_id', 'body'}:
                raise ValueError('Invalid request envelope')
            shipment_id = request['shipment_id']
            validate_shipment_id(shipment_id)
            body = request['body']
            model = ReleaseConfirmation if 'confirmation' in body else ReleaseCheck
            status, data = release(shipment_id, model.model_validate(body))
        except (ValueError, TypeError, AttributeError):
            status, data = 422, {'detail': '배정 해제 요청을 확인해 주세요.'}
        except (psycopg2.Error, OSError) as error:
            logger.warning('Logger release failed (%s)', type(error).__name__)
            status, data = 503, {'detail': '배정 해제 결과를 확인할 수 없습니다. 배정 상태를 새로고침해 주세요.'}
        try:
            self.wfile.write(json.dumps({'status': status, 'data': data}).encode() + b'\n')
        except OSError:
            logger.warning('Logger release client disconnected before receiving the result')


def serve():
    path = Path(os.environ['COLDCHAIN_LOGGER_RELEASE_SOCKET'])
    if path.exists():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError('Invalid release socket path')
        path.unlink()
    os.umask(0o177)
    with socketserver.UnixStreamServer(str(path), ReleaseHandler) as server:
        server.serve_forever()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    serve()
