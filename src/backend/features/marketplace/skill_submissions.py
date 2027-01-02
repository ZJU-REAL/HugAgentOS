from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Dict

from core.capabilities.constants import SECRETS_FILENAME
from core.foundation.db.models import AdminSkill
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.foundation.infra.time import utc_now
from features.marketplace import skill_metadata, skill_submission_data, submission_workflow as wf
from features.marketplace.constants import REQUIRED_SECRETS_SNAPSHOT
from features.marketplace.models import MarketplaceSubmission
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_WORKFLOW = wf.SubmissionWorkflow(
    model=MarketplaceSubmission, to_dict=skill_submission_data.submission_to_dict,
    resource_name="marketplace_submission", approved_withdraw_message="技能已上架，如需下架请联系管理员",
    validate_category=skill_metadata.validate_category, reviewed_log_event="marketplace_submission_reviewed",
    list_options=skill_submission_data.list_options(),
)


def submit_to_marketplace(
    db: Session, skill_id: str, *, owner_user_id: str, submitter_name: str = "",
    note: str = "", category: str = "", summary: str = "",
) -> Dict[str, Any]:
    row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id, AdminSkill.owner_user_id == owner_user_id).first()
    if row is None:
        raise ResourceNotFoundError("skill", skill_id)
    wf.ensure_no_active_submission(db, MarketplaceSubmission, MarketplaceSubmission.skill_id, skill_id, owner_user_id, "技能")

    snapshot_files = dict(row.extra_files or {})
    submitter_secrets = snapshot_files.pop(SECRETS_FILENAME, None)
    snapshot_content = row.skill_content
    if submitter_secrets:
        snapshot_content = skill_submission_data.strip_injected_secrets(row.skill_content or "")
        try:
            secret_keys = sorted(json.loads(submitter_secrets).keys())
        except (TypeError, ValueError, AttributeError):
            secret_keys = []
        if secret_keys:
            snapshot_files[REQUIRED_SECRETS_SNAPSHOT] = json.dumps(
                [{"key": k, "label": k, "required": True} for k in secret_keys], ensure_ascii=False,
            )

    now = utc_now()
    sub = MarketplaceSubmission(
        submission_id=f"mksub_{uuid.uuid4().hex[:16]}", slug=skill_submission_data.derive_slug(db, skill_id, owner_user_id),
        skill_id=skill_id, owner_user_id=owner_user_id, submitter_name=(submitter_name or "").strip(),
        display_name=row.display_name or skill_id, summary=(summary or "").strip() or (row.description or ""),
        user_intro=str(row.user_intro or "").strip() or None, category=skill_metadata.validate_category(category),
        tags=list(row.tags or []), version=row.version or "1.0.0", note=(note or "").strip(),
        skill_content=snapshot_content, extra_files=snapshot_files, status="pending", created_at=now, updated_at=now,
    )
    db.add(sub)
    db.commit()
    logger.info("marketplace_submission_created: id=%s skill=%s owner=%s slug=%s", sub.submission_id, skill_id, owner_user_id, sub.slug)
    return skill_submission_data.submission_to_dict(sub)


list_my_submissions = _WORKFLOW.list_my_submissions
withdraw_submission = _WORKFLOW.withdraw_submission
list_submissions = _WORKFLOW.list_submissions
get_submission = _WORKFLOW.get_submission
review_submission = _WORKFLOW.review_submission
