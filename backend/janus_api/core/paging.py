"""Keyset paging that always agrees with the sort order.

A list endpoint pages with `after_id`: "continue after the row with this id". The row's own sort
values are looked up and the next page starts strictly after them, in the same order the list is
sorted. So the newest-first, oldest-first, by-follow-up or by-last-activity lists all page without
repeats or gaps, and the frontend never needs to know how a list is sorted.

Every sort ends with a unique column (the id) so the order is total.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, and_, false, or_

from janus_api.core.errors import ApiError


@dataclass(frozen=True)
class SortKey:
    """One column of a sort. Nulls always sort last, in either direction."""

    column: Any
    descending: bool = False


def order_by(keys: Sequence[SortKey]) -> list[Any]:
    return [(k.column.desc() if k.descending else k.column.asc()).nulls_last() for k in keys]


def _same(column: Any, value: Any) -> ColumnElement[bool]:
    same: ColumnElement[bool] = column.is_(None) if value is None else column == value
    return same


def _beyond(key: SortKey, value: Any) -> ColumnElement[bool]:
    """Strictly later than `value` in this key's order, nulls last."""
    if value is None:
        return false()  # nothing sorts after a null except through the next key
    later = key.column < value if key.descending else key.column > value
    return or_(later, key.column.is_(None))


def after(keys: Sequence[SortKey], values: Sequence[Any]) -> ColumnElement[bool]:
    """Rows strictly after the row whose sort values are `values` (lexicographic order)."""
    clauses = []
    for i, key in enumerate(keys):
        tied = [_same(keys[j].column, values[j]) for j in range(i)]
        clauses.append(and_(*tied, _beyond(key, values[i])))
    return or_(*clauses)


def missing_anchor() -> ApiError:
    return ApiError(
        "invalid_cursor", "The list changed while you were reading it. Reload the list.", 422
    )
