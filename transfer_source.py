"""Lease-authorized gateway access to a selected Telegram source.

The worker connects over the containers' shared localhost network. The public
route requires an active, manually approved transfer lease on every request.
"""
import re
from uuid import UUID
from fastapi import Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
import import_app as importer


def install_transfer_source(app, base):
    @app.api_route('/_internal/transfer-source/{job_id}', methods=['GET', 'HEAD'])
    async def transfer_source(request: Request, job_id: UUID,
            worker_id: str = Header(default='', alias='X-STRIMA-Worker'),
            lease_token: str = Header(default='', alias='X-STRIMA-Lease'),
            range_header: str = Header(default=None, alias='Range')):
        if not worker_id or len(worker_id) > 150:
            raise HTTPException(403, 'Transfer authorization required')
        try:
            token = str(UUID(lease_token))
        except (ValueError, AttributeError):
            raise HTTPException(403, 'Transfer authorization required')
        try:
            source = await importer._rpc('strima_gateway_transfer_source', {
                'p_admin_key': base.STRIMA_ADMIN_KEY, 'p_job_id': str(job_id),
                'p_worker_id': worker_id, 'p_lease_token': token})
        except Exception:
            raise HTTPException(503, 'Transfer authorization temporarily unavailable')
        if not isinstance(source, dict) or not source.get('channel_id') or not source.get('message_id'):
            raise HTTPException(403, 'Transfer lease is not active')
        try:
            channel_id = int(source['channel_id'])
            message_id = int(source['message_id'])
            message = await base.client.get_messages(channel_id, ids=message_id)
            file_obj = getattr(message, 'file', None)
            if not message or not base.is_video_file(file_obj, message):
                raise HTTPException(404, 'Selected Telegram video is unavailable')
            size = int(getattr(file_obj, 'size', 0) or 0)
            if size <= 0:
                raise HTTPException(404, 'Selected Telegram video is unavailable')
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'Telegram source is temporarily unavailable')
        start, end, partial = base.parse_range_header(range_header, size)
        mime = str(getattr(file_obj, 'mime_type', None) or 'application/octet-stream')
        if not re.fullmatch(r'[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+', mime):
            mime = 'application/octet-stream'
        headers = {'Content-Type': mime, 'Content-Length': str(end-start+1),
                   'Accept-Ranges': 'bytes', 'Cache-Control': 'private, no-store'}
        # Telegram can replace a post's media without changing the post ID or
        # byte length. Bind resume identity to the document when available.
        # Without a document ID the worker fingerprints the first/last bytes.
        document_id = getattr(getattr(message, 'document', None), 'id', None)
        if isinstance(document_id, int) and document_id > 0:
            headers['ETag'] = f'"tg-{channel_id}-{message_id}-{document_id}-{size}"'
        if partial:
            headers['Content-Range'] = f'bytes {start}-{end}/{size}'
        status = 206 if partial else 200
        if request.method == 'HEAD':
            return Response(status_code=status, headers=headers)
        return StreamingResponse(base.telegram_byte_stream(message, start, end), status_code=status, headers=headers)
