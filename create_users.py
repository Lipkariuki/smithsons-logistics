from sqlalchemy.orm import Session
from passlib.context import CryptContext
from database import SessionLocal
from models import User
from settings import required_env

# Setup password hasher
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def create_admin():
    password = required_env('BOOTSTRAP_ADMIN_PASSWORD')
    from services.password_reset import validate_password
    validate_password(password)
    db: Session = SessionLocal()

    try:
        new_phone = "+254722760992"
        existing_admin = db.query(User).filter(User.phone.in_({new_phone,new_phone[1:],"0"+new_phone[4:]})).first()
        if existing_admin:
            print("Existing administrator account unchanged.")
            return

        new_admin = User(
            name="PHIL Admin",
            email="philqaris@gmail.com",
            phone=new_phone,
            password_hash=pwd_context.hash(password),
            role="admin"
        )
        db.add(new_admin)
        db.commit()
        db.refresh(new_admin)

        print("✅ New admin user created!")
    except Exception as e:
        db.rollback()
        print("Admin creation failed; verify configuration and account details")
    finally:
        db.close()


if __name__ == "__main__":
    # Bootstrap is explicit and never runs at application startup. Existing
    # accounts are left intact. Add each driver through the admin portal with
    # their own password; shared driver seeding has been removed.
    required_env('BOOTSTRAP_ADMIN_PASSWORD')
    create_admin()
