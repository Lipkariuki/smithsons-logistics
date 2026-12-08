import logging
import secrets
from settings import jwt_secret

from fastapi import APIRouter, Depends, HTTPException, status, Request, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from jose import JWTError, jwt
from passlib.context import CryptContext
from datetime import datetime, timedelta

from models import User
from database import get_db

logger = logging.getLogger(__name__)

router = APIRouter()

# ✅ OAuth2 setup
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="login")

# ✅ JWT Config
SECRET_KEY = jwt_secret()

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

# ✅ Password hashing config
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
DUMMY_PASSWORD_HASH = pwd_context.hash(secrets.token_urlsafe(32))


def _normalize_password_length(password: str) -> str:
    if password is None:
        return ""
    # bcrypt only supports up to 72 bytes; truncating keeps compatibility with stored hashes
    return password[:72]


def verify_password(plain_password, hashed_password):
    try:
        return pwd_context.verify(_normalize_password_length(plain_password), hashed_password)
    except ValueError:
        # If bcrypt refuses the input (e.g., password longer than 72 bytes), treat as invalid credentials
        return False


def get_password_hash(password):
    return pwd_context.hash(_normalize_password_length(password))


def create_access_token(data: dict, expires_delta: timedelta = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire, "iat": datetime.utcnow()})
    encoded = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    logger.debug("Access token created")
    return encoded


def normalize_ke_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    p = phone.strip().replace(" ", "").replace("-", "")
    if p.startswith("+254"):
        return p
    if p.startswith("254"):
        return "+" + p
    if p.startswith("0") and len(p) == 10:
        return "+254" + p[1:]
    if len(p) == 9 and p.startswith("7"):
        return "+254" + p
    return p

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials. Please log in again.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            logger.info("Authentication rejected: missing subject")
            raise credentials_exception
        user_id = int(user_id)
    except (JWTError, ValueError, TypeError):
        logger.info("Authentication rejected: invalid or expired token")
        raise credentials_exception

    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not getattr(user, "is_active", True):
        logger.info("Authentication rejected: unavailable account")
        raise credentials_exception

    from services import admin_security as sec
    cutoff = getattr(user, 'auth_revoked_before', None)
    if cutoff:
        try:
            if float(payload.get('auth_time', payload.get('iat', 0))) <= sec.epoch(cutoff):
                raise credentials_exception
        except (ValueError, TypeError):
            raise credentials_exception
    if payload.get('sid'):
        session = db.get(sec.TrustedSession, payload['sid'])
        verified, _ = sec.validate_session(db, session)
        if verified.id != user.id:
            raise credentials_exception
    elif sec.requires_otp(db, user):
        raise credentials_exception
    if sec.enabled() and not payload.get('sid'):
        last = db.query(sec.Audit).filter(sec.Audit.record_type == 'user', sec.Audit.record_id == str(user.id),
            sec.Audit.action == 'authentication_revoked').order_by(sec.Audit.created_at.desc()).first()
        if last and payload.get('auth_time', payload.get('iat', 0)) <= sec.epoch(last.created_at):
            raise credentials_exception
    logger.debug("Authentication succeeded")
    return user


def require_role(required):
    """Return a dependency that ensures the current user has the required role.

    `required` may be a single role string or an iterable of allowed roles.
    """
    def role_checker(current_user: User = Depends(get_current_user)):
        # allow both a single role or a collection of roles
        try:
            is_collection = not isinstance(required, (str, bytes)) and hasattr(required, "__iter__")
        except Exception:
            is_collection = False

        if is_collection:
            if current_user.role not in required:
                raise HTTPException(status_code=403, detail="Insufficient permissions")
        else:
            if current_user.role != required:
                raise HTTPException(status_code=403, detail="Insufficient permissions")

        return current_user

    return role_checker


@router.post("/auth/login")
@router.post("/login")
def login(request: Request, response: Response, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    from services import admin_security as sec
    raw = form_data.username.strip()
    normalized = sec.phone(raw)
    if sec.enabled() or sec.otp_enabled():
        # Hash phone identifiers; no raw credentials in rate-limit storage.
        import hashlib
        sec.limit(db, 'login-ip:' + (request.client.host if request.client else 'unknown'), 100, 900)
        sec.limit(db, 'login-phone:' + hashlib.sha256(normalized.encode()).hexdigest(), 20, 900)
        db.commit()
    variants = {raw, normalized}
    if normalized.startswith('+254'):
        variants.update({normalized[1:], '0' + normalized[4:]})
    matches = db.query(User).filter(User.phone.in_(variants)).with_for_update(read=True).all()
    # Refuse ambiguous historical phone aliases rather than selecting an account.
    user = matches[0] if len(matches) == 1 else None
    valid_password = verify_password(form_data.password, user.password_hash if user else DUMMY_PASSWORD_HASH)
    if not user or not getattr(user, "is_active", True) or not valid_password:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    response.headers['Cache-Control'] = 'no-store'
    if sec.requires_otp(db, user):
        if not sec.otp_enabled():
            raise HTTPException(503, 'Login verification is temporarily unavailable. Contact an administrator.')
        from routers.admin_sessions import issue_challenge, _token
        if not request.query_params.get('reauthenticate') and request.cookies.get(sec.session_cookie()):
            sec.check_origin(request)
            try:
                trusted_user, trusted = sec.session_user(db, request.cookies.get(sec.session_cookie()))
                if trusted_user.id == user.id:
                    return _token(user, trusted)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
        return issue_challenge(db, user, request, response)

    access_token = create_access_token(data={
        "sub": str(user.id),
        "role": user.role, "auth_time": sec.epoch(sec.now())
    })

    return {"access_token": access_token, "token_type": "bearer"}
