"""Personal suggested questions for the signed-in user's homepage."""

from core.auth.backend import UserContext, get_current_user
from core.chat import home_suggestions
from core.db.engine import get_db
from core.infra.responses import success_response
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/home-suggestions", tags=["Users"])


@router.get("", summary="获取本人的首页建议问题")
def get_home_suggestions(
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)
):
    """返回根据本人近期对话生成的建议问题；管理员关闭时 questions 为空。"""
    return success_response(data=home_suggestions.get_suggestions(db, str(user.user_id)))
