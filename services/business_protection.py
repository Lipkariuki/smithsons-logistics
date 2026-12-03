"""Archive fuel without changing historical rows or adding deletion elsewhere."""
from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria
from services import admin_security as sec
from models import FuelExpense

@event.listens_for(Session, 'do_orm_execute')
def hide_archived_fuel(state):
    if state.is_select and not state.execution_options.get('include_archived'):
        state.statement = state.statement.options(with_loader_criteria(FuelExpense,
            lambda cls: cls.is_deleted.is_(False), include_aliases=True))

# Actor context propagates from the ASGI request to sync endpoint worker threads.
# Raw-SQL monthly financial modules retain their existing immutable audit history.
from sqlalchemy import inspect
from models import User, Expense, Commission, Order, Trip, Vehicle
actor_context = sec.actor_context
protected = (User, Expense, Commission, Order, Trip, Vehicle, FuelExpense)


def safe(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)


@event.listens_for(Session, 'before_flush')
def audit_business_changes(db, flush_context, instances):
    if not sec.enabled():
        return
    for obj in list(db.deleted):
        if isinstance(obj, protected):
            from fastapi import HTTPException
            raise HTTPException(409, 'This business record must be retained. Use an authorized archive or correction.')
    actor = actor_context.get()
    if actor is None:
        return
    for obj in list(db.dirty):
        if not isinstance(obj, protected):
            continue
        changes = {}
        state = inspect(obj)
        for column in state.mapper.column_attrs:
            history = state.attrs[column.key].history
            if not history.has_changes():
                continue
            if column.key in {'password_hash', 'phone', 'email'}:
                changes[column.key] = {'changed': True}
            else:
                changes[column.key] = {'before': safe(history.deleted[0]) if history.deleted else None,
                                       'after': safe(history.added[0]) if history.added else None}
        if changes:
            sec.audit(db, actor, 'modified', obj.__tablename__, obj.id, {'changes': changes})
