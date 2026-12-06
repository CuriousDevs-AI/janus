from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from janus_api.core.ids import IdText


class GoalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str = Field(min_length=1, max_length=30)
    subjectKind: str = Field(min_length=1, max_length=20)
    subjectId: IdText | None = None
    periodKey: str = Field(min_length=1, max_length=20)
    amount: Decimal = Field(ge=0)
    allocation: str = "manual"


class GoalOut(BaseModel):
    id: str
    metric: str
    subjectKind: str
    subjectId: str | None
    periodKey: str
    amount: str
    allocation: str
    setBy: str
    createdAt: datetime
    updatedAt: datetime


class GoalGridCell(BaseModel):
    periodKey: str
    amount: str
    goalId: str | None = None
