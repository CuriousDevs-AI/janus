"""The worker's knowledge lane: reads one waiting file or web page and writes its passages.

The claim is committed on its own (it counts the attempt), so a file that crashes the reader is
tried at most three times, then shown as failed instead of being retried for ever.
"""

import logging

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.ai.models import KnowledgeFile, KnowledgeSource
from janus_api.core.tenancy import set_context
from janus_api.knowledge import fetch, parse
from janus_api.knowledge.service import failed, write_passages
from janus_api.knowledge.text import Piece

log = logging.getLogger("janus")
MAX_ATTEMPTS = 3


async def read(db: AsyncSession, row: KnowledgeSource) -> list[Piece]:
    if row.type == "file":
        file = await db.scalar(select(KnowledgeFile).where(KnowledgeFile.source_id == row.id))
        if file is None:
            raise parse.Unreadable("The file is missing. Upload it again.")
        data = await db.scalar(select(KnowledgeFile.data).where(KnowledgeFile.id == file.id))
        return parse.read_file(row.format or file.filename.rsplit(".", 1)[-1], data or b"")
    if row.type == "url" and row.url:
        page = await fetch.fetch(row.url)
        if page.content_type == "application/pdf" or page.data.startswith(b"%PDF-"):
            row.format = "pdf"
            return parse.read_pdf(page.data)
        if page.content_type in ("text/plain", "text/csv"):
            row.format = "txt"
            return parse.read_text(page.data)
        if page.content_type not in ("text/html", "application/xhtml+xml", ""):
            raise parse.Unreadable("This link is not a web page or PDF Janus can read.")
        title, pieces = parse.read_html(page.data, page.charset)
        row.format = "html"
        if title and row.url and row.name == (fetch.check_url(row.url)[1]):
            row.name = title[:200]
        return pieces
    raise parse.Unreadable("Nothing to read in this source.")


async def index_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_knowledge_source()"))).first()
    if claim is None:
        return False
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=claim.tenant_id)
        row = await db.scalar(
            select(KnowledgeSource).where(KnowledgeSource.id == claim.id).with_for_update()
        )
        if row is None or row.status != "processing":
            return True
        if claim.attempts > MAX_ATTEMPTS:
            failed(row, "Janus tried three times and could not read this. Upload it again.")
            return True
        version = row.version
        try:
            pieces = await read(db, row)
            if row.version == version:
                await write_passages(db, row, pieces)
        except parse.Unreadable as error:
            failed(row, str(error))
        log.info('{"event": "knowledge_indexed", "status": "%s"}', row.status)
    return True
