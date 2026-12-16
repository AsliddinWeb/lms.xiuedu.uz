"""Qotib qolgan egress yozuvlarini tiklash (status='stopping' qolib ketganlar).

LiveKit webhook kelmasa (masalan, webhook config yo'q bo'lgan davrda) yozuv
`stopping` holatida qoladi. Bu skript MinIO'dagi faylni tekshiradi:
  - fayl bor  -> 'finalized' (hajm MinIO'dan, davomiylik ffprobe bilan)
  - fayl yo'q -> 'failed'

Sukut bo'yicha faqat ko'rsatadi (dry-run). O'zgartirish uchun --apply:
    python -m app.modules.live.recover_recordings
    python -m app.modules.live.recover_recordings --apply
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from datetime import UTC, datetime, timedelta

from minio.error import S3Error
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.storage import get_minio_client
from app.db import models as _models  # noqa: F401 — barcha mapper'lar
from app.modules.live.models import LiveRecording, LiveSession
from app.modules.live.recording import has_ffprobe, probe_duration_seconds

# Shundan yangi 'stopping' yozuvlarga tegmaymiz — egress hali ishlayotgan bo'lishi mumkin
MIN_AGE = timedelta(hours=1)


def _probe(client, key: str) -> int | None:  # noqa: ANN001
    if not has_ffprobe():
        return None
    with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
        client.fget_object(settings.MINIO_BUCKET, key, tmp.name)
        return probe_duration_seconds(tmp.name)


async def main(apply: bool) -> int:
    client = get_minio_client()
    cutoff = datetime.now(UTC) - MIN_AGE
    async with SessionLocal() as db:
        recs = (
            await db.execute(
                select(LiveRecording)
                .where(LiveRecording.status == "stopping", LiveRecording.started_at < cutoff)
                .order_by(LiveRecording.id)
            )
        ).scalars().all()
        if not recs:
            print("Qotib qolgan yozuv yo'q.")
            return 0
        for rec in recs:
            size: int | None = None
            if rec.object_key:
                try:
                    size = client.stat_object(settings.MINIO_BUCKET, rec.object_key).size
                except S3Error:
                    size = None
            if size:
                duration = _probe(client, rec.object_key) if apply else None
                action = "finalized"
            else:
                duration = None
                action = "failed"
            print(
                f"rec={rec.id} session={rec.session_id} started={rec.started_at:%Y-%m-%d %H:%M} "
                f"key={rec.object_key} size={size} -> {action}"
                + (f" duration={duration}s" if duration else "")
            )
            if not apply:
                continue
            rec.status = action
            rec.finalized_at = datetime.now(UTC)
            if action == "finalized":
                rec.file_size_bytes = size
                rec.duration_seconds = duration
                sess = await db.get(LiveSession, rec.session_id)
                if sess is not None and not sess.recording_url:
                    base = settings.MINIO_PUBLIC_URL.rstrip("/")
                    sess.recording_url = f"{base}/{settings.MINIO_BUCKET}/{rec.object_key}"
                    sess.recording_size_bytes = size
                    sess.recording_duration_seconds = duration
                    sess.recording_mime_type = "video/mp4"
        if apply:
            await db.commit()
            print(f"Saqlandi: {len(recs)} ta yozuv.")
        else:
            print("Dry-run — o'zgartirish uchun --apply qo'shing.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--apply" in sys.argv[1:])))
