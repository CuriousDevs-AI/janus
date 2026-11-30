"""CRM Management → Lead scoring: /v1/crm/lead-scoring/… (settings:manage).

`company` is the company's model; a CRM workspace id is that CRM's own. A lead's own score and
its reasons are read at GET /v1/leads/{id}/score (crm/router.py), as the person asking may see
the lead; the AI record panel and any other screen use that.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request

from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.crm import scoring_config

router = APIRouter(prefix="/v1/crm/lead-scoring", tags=["Lead scoring"])
Manager = Annotated[Actor, Depends(require("settings:manage"))]
ModelKey = Annotated[str, Path(pattern=r"^(company|[0-9]{1,18})$")]


@router.get("")
async def lead_scoring(actor: Manager, db: Db) -> dict[str, Any]:
    """Every scoring model, the signals and custom fields rules can use, and learned models."""
    return await scoring_config.overview(db, actor.session.tenant_id)


@router.get("/{key}/versions")
async def versions(key: ModelKey, actor: Manager, db: Db) -> list[dict[str, Any]]:
    """The saved versions of one model, newest first: who changed what, when."""
    return await scoring_config.history(db, actor.session.tenant_id, key)


@router.put("/{key}")
async def save_model(
    key: ModelKey, data: scoring_config.ModelIn, actor: Manager, db: Db, request: Request
) -> dict[str, Any]:
    """Saves a new version; the worker rescores the model's open leads in batches."""
    return await scoring_config.save(
        db, actor.session.tenant_id, actor.user.id, key, data, request_ip(request)
    )


@router.post("/{key}/preview")
async def preview_model(
    key: ModelKey, data: scoring_config.PreviewIn, actor: Manager, db: Db
) -> dict[str, Any]:
    """How the 10 most recent leads would score with these settings; nothing is saved."""
    return await scoring_config.preview(db, actor.session.tenant_id, key, data)


@router.post("/{key}/retrain", status_code=202)
async def retrain(key: ModelKey, actor: Manager, db: Db) -> dict[str, Any]:
    """Asks the worker to train the learned model again (it also does so weekly)."""
    return await scoring_config.request_retrain(db, actor.session.tenant_id, actor.user.id, key)
