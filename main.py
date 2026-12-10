from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
# Load validated platform/local settings before importing database and services.
import settings

from database import Base, engine
from sqlalchemy import text
from routers import (
    auth,
    users,
    vehicles,
    orders,
    trips,
    expenses,
    commissions,
    admin,
    driver_trips,
    partner_dashboard,
    partner_orders,
    driver_expense,
    rates,
    metadata,
    reports,
    dhl_reports,
    fleet,
    monthly_expense_reports,
)
import asyncio
import os
import re

import services.business_protection  # install archive read filtering

app = FastAPI()
from services.security_requests import SecurityWrites
app.add_middleware(SecurityWrites)
from services.dhl_performance import install as install_dhl_performance
install_dhl_performance(app,engine)

# ✅ CORS setup — configurable via env, with safe defaults
# - CORS_ORIGINS: comma-separated list (exact origins)
# - CORS_ORIGIN_REGEX: optional regex to allow a domain family (e.g., subdomains)
default_origins = [
    "http://localhost:5173",
    "https://smithsons-logistics-frontend.onrender.com",
    "https://www.smithsons.co.ke",
    "https://smithsons.co.ke",
]
env_origins = os.getenv("CORS_ORIGINS", "").strip()
allow_origins = [o.strip() for o in env_origins.split(",") if o.strip()] or default_origins

allow_origin_regex = os.getenv(
    "CORS_ORIGIN_REGEX",
    r"^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$|^https?:\/\/([a-z0-9-]+\.)*smithsons\.co\.ke$",
).strip()

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_origin_regex=allow_origin_regex if allow_origin_regex else None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Content-Length", "X-Request-ID", "X-Release-Commit", "Server-Timing"],
)

# ✅ Include all routers BEFORE static files
from routers import admin_sessions, security_audit, password_reset, recovery_bootstrap, phone_verification
app.include_router(security_audit.router)
app.include_router(admin_sessions.router)
app.include_router(password_reset.router)
app.include_router(recovery_bootstrap.router)
app.include_router(phone_verification.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(vehicles.router)
app.include_router(orders.router)
app.include_router(trips.router)
app.include_router(expenses.router)
app.include_router(commissions.router)
app.include_router(admin.router)
app.include_router(partner_dashboard.router)
app.include_router(partner_orders.router)
app.include_router(driver_trips.router)
app.include_router(rates.router, tags=["Rates"])
app.include_router(driver_expense.router)
app.include_router(metadata.router)
app.include_router(reports.router)
app.include_router(dhl_reports.router)
app.include_router(monthly_expense_reports.create_router(
    monthly_expense_reports.get_connection, auth.require_role('admin')
))
from routers import monthly_statement_documents
app.include_router(monthly_statement_documents.create_router(
    monthly_expense_reports.get_connection, auth.require_role('admin')
))
from routers import monthly_files
app.include_router(monthly_files.create_router(
    monthly_expense_reports.get_connection, auth.require_role('admin')
))
from routers import monthly_payouts
app.include_router(monthly_payouts.create_router(
    monthly_expense_reports.get_connection, auth.require_role('admin')
))
app.include_router(fleet.router)

fleet_scheduler_task = None

@app.on_event("startup")
async def startup():
    global fleet_scheduler_task
    from services.admin_security import validate_configuration
    validate_configuration(engine)
    Base.metadata.create_all(bind=engine)
    # One-time normalization: convert blank optional fields to NULL
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE orders
                SET invoice_number = NULL
                WHERE invoice_number IS NOT NULL AND TRIM(invoice_number) = '';
            """))
            conn.execute(text("""
                UPDATE orders
                SET purchase_order_number = NULL
                WHERE purchase_order_number IS NOT NULL AND TRIM(purchase_order_number) = '';
            """))
            conn.execute(text("""
                UPDATE orders
                SET dispatch_note_number = NULL
                WHERE dispatch_note_number IS NOT NULL AND TRIM(dispatch_note_number) = '';
            """))
            conn.execute(text("""
                UPDATE orders
                SET order_number = 'ORD-' || id
                WHERE TRIM(order_number) = ''
            """))
            conn.execute(text("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS fuel_litres DOUBLE PRECISION
            """))
            conn.execute(text("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS driver_details VARCHAR(255)
            """))
            conn.execute(text("""
                ALTER TABLE users
                ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true
            """))
            conn.execute(text("""
                ALTER TABLE users
                ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP NULL
            """))
            conn.execute(text("""
                UPDATE users
                SET is_active = true
                WHERE is_active IS NULL
            """))
    except Exception:
        # Avoid blocking app startup if cleanup fails; logs are visible in platform
        pass

    if os.getenv("FLEET_SCHEDULER_ENABLED", "true").lower() in {"1", "true", "yes"}:
        from services.fleet_notifications import fleet_notification_scheduler

        fleet_scheduler_task = asyncio.create_task(fleet_notification_scheduler())


@app.on_event("shutdown")
async def shutdown():
    global fleet_scheduler_task
    if fleet_scheduler_task:
        fleet_scheduler_task.cancel()
        try:
            await fleet_scheduler_task
        except asyncio.CancelledError:
            pass
        fleet_scheduler_task = None

# ✅ Mount static files AFTER routers — prevents catch-all from hijacking API
if os.path.exists("dist"):
    app.mount("/", StaticFiles(directory="dist", html=True), name="static")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        return FileResponse("dist/index.html")
