"""Read-only audit access. There are intentionally no audit-write/delete APIs."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from database import get_db
from models import FuelExpense, Expense
from routers.auth import require_role
from services import admin_security as sec

router = APIRouter(prefix='/security', tags=['Security audit'], dependencies=[Depends(require_role('admin'))])

@router.get('/audit')
def events(record_type: str | None = None, record_id: str | None = None,
           limit: int = Query(50, ge=1, le=100), before: str | None = None,
           db: Session = Depends(get_db)):
    if not sec.enabled():
        raise HTTPException(404, 'Not found')
    query = db.query(sec.Audit)
    if record_type: query = query.filter(sec.Audit.record_type == record_type)
    if record_id: query = query.filter(sec.Audit.record_id == record_id)
    if before:
        from datetime import datetime
        try: stamp = datetime.fromisoformat(before)
        except ValueError: raise HTTPException(400, 'Invalid audit cursor')
        query = query.filter(sec.Audit.created_at < stamp)
    records = query.order_by(sec.Audit.created_at.desc()).limit(limit).all()
    return [{'id': r.id, 'actor_id': r.actor_id, 'action': r.action, 'record_type': r.record_type,
             'record_id': r.record_id, 'timestamp': r.created_at.isoformat(), 'changes': r.details} for r in records]

@router.get('/archives')
def archives(limit: int = Query(50, ge=1, le=100), db: Session = Depends(get_db)):
    if not sec.enabled():
        raise HTTPException(404, 'Not found')
    fuel = db.query(FuelExpense).execution_options(include_archived=True).filter(FuelExpense.is_deleted.is_(True)).order_by(FuelExpense.id.desc()).limit(limit).all()
    expenses = db.query(Expense).filter(Expense.is_deleted.is_(True)).order_by(Expense.id.desc()).limit(limit).all()
    return {'fuel': [{'id':r.id,'trip_id':r.trip_id,'amount':r.amount} for r in fuel],
            'expenses':[{'id':r.id,'trip_id':r.trip_id,'amount':r.amount,'description':r.description} for r in expenses]}
