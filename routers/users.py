from datetime import datetime
import re
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from typing import List
from models import User
from database import get_db
from schemas import UserCreate, UserOut, UserUpdate
from routers.auth import get_current_user, require_role, get_password_hash
from services import admin_security as sec

router = APIRouter(prefix="/users", tags=["Users"])


def _normalize_optional_string(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _valid_phone(number):
    if not re.fullmatch(r'\+[1-9]\d{7,14}', number or ''):
        raise HTTPException(400, 'Enter a valid phone number, including its country code.')


def _valid_new_password(password):
    if len(password) < 8 or len(password.encode('utf-8')) > 72:
        raise HTTPException(400, 'Use a password of at least 8 characters and at most 72 UTF-8 bytes.')


def _ensure_unique_user_fields(db: Session, phone: str | None, email: str | None, user_id: int | None = None):
    query = db.query(User)
    if phone and phone.startswith("+254"):
        variants = {phone, phone[1:], "0" + phone[4:]}
        duplicate = query.filter(User.phone.in_(variants), User.id != user_id if user_id is not None else True).first()
        if duplicate:
            raise HTTPException(400, "Phone number already registered")
    if user_id is not None:
        query = query.filter(User.id != user_id)

    if phone:
        existing = query.filter(User.phone == phone).first()
        if existing:
            raise HTTPException(status_code=400, detail="Phone number already registered")

    if email:
        existing = query.filter(User.email == email).first()
        if existing:
            raise HTTPException(status_code=400, detail="Email already registered")

@router.get("/me", response_model=UserOut)
def get_my_user(current_user: User = Depends(get_current_user)):
    return current_user


@router.get("/", response_model=List[UserOut], dependencies=[Depends(require_role("admin"))])
def list_users(
    role: str = None,
    include_inactive: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(User)
    if role:
        roles = [r.strip() for r in role.split(",") if r.strip()]
        if roles:
            if len(roles) == 1:
                query = query.filter(User.role == roles[0])
            else:
                query = query.filter(User.role.in_(roles))
    if include_inactive:
        if current_user.role != "admin":
            raise HTTPException(status_code=403, detail="Insufficient permissions")
    else:
        query = query.filter(User.is_active.is_(True))
    return query.order_by(User.name.asc()).all()

@router.post("/", response_model=UserOut)
def create_user(user: UserCreate, request: Request, db: Session = Depends(get_db), current_user: User = Depends(require_role("admin"))):
    if sec.enabled():
        sec.require_recent(request, db, current_user)
        sec.lock(db, "user-administration")
        sec.limit(db, "user-create:" + str(current_user.id), 30, 3600)
    phone = sec.phone(_normalize_optional_string(user.phone))
    email = _normalize_optional_string(user.email)
    name = _normalize_optional_string(user.name)
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    if not phone:
        raise HTTPException(status_code=400, detail="Phone number is required")

    _valid_phone(phone)
    _ensure_unique_user_fields(db, phone=phone, email=email)
    _valid_new_password(user.password)

    hashed_password = get_password_hash(user.password)

    db_user = User(
        name=name,
        email=email,
        phone=phone,
        password_hash=hashed_password,
        role=user.role,
        is_active=True,
        deleted_at=None,
    )
    db.add(db_user)
    db.flush()
    if sec.enabled():
        sec.audit(db, current_user.id, 'created', 'user', db_user.id, {'role': db_user.role})
    db.commit()
    db.refresh(db_user)
    return db_user


@router.post("/drivers", response_model=UserOut)
def create_driver(
    user: UserCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    driver_payload = user.model_copy(update={"role": "driver"})
    return create_user(user=driver_payload, request=request, db=db, current_user=current_user)


@router.put("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    # Serialize the last-admin predicate even when requests target different users.
    sec.lock(db, 'user-administration')
    db_user = db.query(User).filter(User.id == user_id).with_for_update().first()
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")

    before = {'role': db_user.role, 'is_active': db_user.is_active}
    security_change = any(getattr(payload, key) is not None for key in ['phone', 'password', 'role', 'is_active'])
    removing_admin = db_user.role == 'admin' and (payload.is_active is False or (payload.role is not None and payload.role != 'admin'))
    if payload.is_active is False and db_user.id == current_user.id:
        raise HTTPException(409, 'You cannot deactivate your own account.')
    if removing_admin and db_user.is_active:
        count = db.query(User).filter(User.role == 'admin', User.is_active.is_(True)).count()
        if count <= 1:
            raise HTTPException(409, 'The last active administrator cannot be deactivated or demoted.')
    if sec.enabled() and security_change:
        sec.require_recent(request, db, current_user)
    if payload.phone is not None and sec.phone(payload.phone) != sec.phone(db_user.phone):
        sec.require_recent(request, db, current_user)
        raise HTTPException(409, 'Phone changes require independent identity and ownership verification. Contact the authorized recovery administrator; editing a phone cannot enable password recovery.')
    if payload.name is not None:
        name = _normalize_optional_string(payload.name)
        if not name:
            raise HTTPException(status_code=400, detail="Name is required")
        db_user.name = name

    if payload.phone is not None:
        phone = sec.phone(_normalize_optional_string(payload.phone))
        if not phone:
            raise HTTPException(status_code=400, detail="Phone number is required")
        _valid_phone(phone)
        _ensure_unique_user_fields(db, phone=phone, email=None, user_id=user_id)
        if sec.phone(db_user.phone) != phone:
            db_user.phone = phone

    if payload.email is not None:
        email = _normalize_optional_string(payload.email)
        _ensure_unique_user_fields(db, phone=None, email=email, user_id=user_id)
        db_user.email = email

    if payload.password is not None:
        if not payload.password.strip():
            raise HTTPException(status_code=400, detail="Password cannot be blank")
        _valid_new_password(payload.password)
        db_user.password_hash = get_password_hash(payload.password)

    if payload.role is not None:
        db_user.role = payload.role

    if payload.is_active is not None:
        db_user.is_active = payload.is_active
        db_user.deleted_at = None if payload.is_active else (db_user.deleted_at or datetime.utcnow())

    if security_change:
        sec.revoke(db, db_user.id)
    if sec.enabled():
        sec.audit(db, current_user.id, 'updated', 'user', db_user.id,
            {'before': before, 'after': {'role': db_user.role, 'is_active': db_user.is_active},
             'password_changed': payload.password is not None, 'phone_changed': payload.phone is not None})
    db.commit()
    db.refresh(db_user)
    return db_user


@router.put("/drivers/{driver_id}", response_model=UserOut)
def update_driver(
    driver_id: int,
    payload: UserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    driver = db.query(User).filter(User.id == driver_id, User.role == "driver").first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    driver_payload = payload.model_copy(update={"role": "driver"})
    return update_user(user_id=driver_id, payload=driver_payload, request=request, db=db, current_user=current_user)


@router.delete("/drivers/{driver_id}", response_model=UserOut)
def deactivate_driver(
    driver_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    driver = db.query(User).filter(User.id == driver_id, User.role == "driver").first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")
    return update_user(driver_id, UserUpdate(is_active=False), request, db, current_user)
