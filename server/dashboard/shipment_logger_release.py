"""Dashboard routes for checking and closing a finished logger assignment."""

import json
import logging
import os
import socket
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator
from starlette.concurrency import run_in_threadpool


router = APIRouter(tags=['송장 로거 배정'])
logger = logging.getLogger(__name__)
REQUEST_LIMIT = 4096
RESPONSE_LIMIT = 16384


class ReleaseCheck(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cmd_id: UUID4
    final_seq: int | None = Field(default=None, strict=True, ge=0, le=4294967295)
    evidence: Literal['hub_close_report', 'verified_rds_backup'] | None = None
    zero_records: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def require_evidence(self):
        if self.zero_records and (self.final_seq is not None or self.evidence is not None):
            raise ValueError('A zero-record shipment has no final measurement sequence')
        if (self.final_seq is None) != (self.evidence is None):
            raise ValueError('A confirmed sequence and its source are required together')
        return self


class ReleaseConfirmation(ReleaseCheck):
    confirmation: str = Field(strict=True, min_length=1, max_length=100)


def release_enabled():
    return bool(os.environ.get('COLDCHAIN_LOGGER_RELEASE_SOCKET'))


def validate_shipment_id(shipment_id):
    if not 1 <= len(shipment_id) <= 50 or any(ord(char) < 32 for char in shipment_id):
        raise ValueError('Invalid shipment ID')


def release_request(shipment_id, body):
    address = os.environ.get('COLDCHAIN_LOGGER_RELEASE_SOCKET')
    if not address:
        raise OSError('Release service is unavailable')
    wire = json.dumps({'shipment_id': shipment_id, 'body': body.model_dump(mode='json')})
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(40)
        connection.connect(address)
        connection.sendall(wire.encode() + b'\n')
        with connection.makefile('rb') as stream:
            response = stream.readline(RESPONSE_LIMIT + 1)
    if not response.endswith(b'\n') or len(response) > RESPONSE_LIMIT:
        raise ValueError('Invalid release response')
    result = json.loads(response)
    return result['status'], result['data']


async def run_release(shipment_id, request, model):
    if request.headers.get('origin', '').rstrip('/') != str(request.base_url).rstrip('/'):
        raise HTTPException(403, 'AWS 대시보드에서 로거 배정을 확인해 주세요.')
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'JSON 요청이 필요합니다.')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > REQUEST_LIMIT:
            raise HTTPException(413, '요청 내용이 너무 큽니다.')
    try:
        validate_shipment_id(shipment_id)
        body = model.model_validate_json(bytes(raw))
    except ValueError:
        raise HTTPException(422, '송장과 로거 배정, 종료 순번 및 확인 근거를 다시 확인해 주세요.') from None
    try:
        status, data = await run_in_threadpool(release_request, shipment_id, body)
    except (OSError, ValueError, KeyError, AttributeError) as error:
        logger.warning('Logger release service unavailable (%s)', type(error).__name__)
        raise HTTPException(503, '배정 해제 결과를 확인할 수 없습니다. 배정 상태를 새로고침해 주세요.') from None
    return JSONResponse(data, status_code=status, headers={'Cache-Control': 'no-store'})


@router.post('/api/shipments/{shipment_id}/logger-release/check', summary='로거 배정 해제 조건 점검')
async def check_release(shipment_id: str, request: Request):
    return await run_release(shipment_id, request, ReleaseCheck)


@router.post('/api/shipments/{shipment_id}/logger-release', summary='배송완료 또는 기록 0건 송장의 로거 배정 해제')
async def apply_release(shipment_id: str, request: Request):
    return await run_release(shipment_id, request, ReleaseConfirmation)
