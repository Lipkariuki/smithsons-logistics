from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    ForeignKey,
    DateTime,
    Enum,
    Text,
    UniqueConstraint,
    Date,
    Boolean,
    LargeBinary,
)
from sqlalchemy.orm import relationship
from datetime import datetime
from database import Base

# ✅ User (admin, owner, driver)
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    email = Column(String, unique=True, nullable=True, index=True)
    phone = Column(String, unique=True, nullable=True, index=True)
    password_hash = Column(String, nullable=False)
    role = Column(Enum("admin", "owner", "driver", name="user_roles"), default="owner")
    is_active = Column(Boolean, default=True, server_default="true", nullable=False)
    deleted_at = Column(DateTime, nullable=True)
    auth_revoked_before = Column(DateTime, nullable=True)

    vehicles = relationship("Vehicle", back_populates="owner")
    trips = relationship("Trip", back_populates="driver")


# ✅ Vehicle
class Vehicle(Base):
    __tablename__ = "vehicles"

    id = Column(Integer, primary_key=True, index=True)
    plate_number = Column(String, unique=True)
    owner_id = Column(Integer, ForeignKey("users.id"))
    size = Column(String, nullable=True)

    owner = relationship("User", back_populates="vehicles")
    trips = relationship("Trip", back_populates="vehicle")


class FleetVehicleCompliance(Base):
    """Fleet-only metadata attached to an existing operational vehicle."""

    __tablename__ = "fleet_vehicle_compliance"

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), unique=True, nullable=False, index=True)
    make_model = Column(String, nullable=True)
    insurance_provider = Column(String, nullable=True)
    insurance_policy_number = Column(String, nullable=True)
    insurance_expiry_date = Column(Date, nullable=True, index=True)
    inspection_expiry_date = Column(Date, nullable=True, index=True)
    service_interval_km = Column(Integer, nullable=True)
    current_mileage = Column(Integer, nullable=True)
    last_service_date = Column(Date, nullable=True)
    last_service_mileage = Column(Integer, nullable=True)
    next_service_due_mileage = Column(Integer, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class FleetDriverCompliance(Base):
    """Fleet-only compliance metadata attached to an existing driver user."""

    __tablename__ = "fleet_driver_compliance"

    id = Column(Integer, primary_key=True, index=True)
    driver_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False, index=True)
    driver_license_number = Column(String, nullable=True)
    driver_license_expiry_date = Column(Date, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class FleetNotificationHistory(Base):
    """Immutable audit record and idempotency guard for fleet reminders."""

    __tablename__ = "fleet_notification_history"

    id = Column(Integer, primary_key=True, index=True)
    deduplication_key = Column(String, unique=True, nullable=False, index=True)
    entity_type = Column(String, nullable=False, index=True)
    entity_id = Column(Integer, nullable=False, index=True)
    notification_type = Column(String, nullable=False, index=True)
    reminder_threshold = Column(String, nullable=False)
    due_date = Column(Date, nullable=True)
    due_mileage = Column(Integer, nullable=True)
    recipient = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="pending", index=True)
    provider_response = Column(Text, nullable=True)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ✅ Order
class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    order_number = Column(String, unique=True, nullable=False)
    invoice_number = Column(String, unique=True, index=True)
    purchase_order_number = Column(String, nullable=True)
    dispatch_note_number = Column(String, nullable=True)
    date = Column(DateTime, default=datetime.utcnow)
    

    # ✅ Product fields
    product_type = Column(String)
    product_description = Column(Text, nullable=True)

    truck_plate = Column(String)
    destination = Column(String)
    cases = Column(Integer)
    price_per_case = Column(Float)
    total_amount = Column(Float)
    fuel_litres = Column(Float, nullable=True)
    driver_details = Column(String, nullable=True)
    dispatch_note = Column(Text, nullable=True)

    trip = relationship("Trip", back_populates="order", uselist=False)
    driver_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    driver = relationship("User")


# ✅ Trip
class Trip(Base):
    __tablename__ = "trips"

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"))
    driver_id = Column(Integer, ForeignKey("users.id"))
    order_id = Column(Integer, ForeignKey("orders.id"))
    status = Column(Enum("started", "completed", "cancelled", name="trip_status"), default="started")
    reimbursement_status = Column(Enum("paid", "unpaid", name="reimbursement_status"), default="unpaid")
    dispatch_note = Column(Text, nullable=True)
    revenue = Column(Float, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicle = relationship("Vehicle", back_populates="trips")
    driver = relationship("User", back_populates="trips")
    order = relationship("Order", back_populates="trip")
    expenses = relationship("Expense", back_populates="trip")
    commission = relationship("Commission", back_populates="trip", uselist=False)
    fuel_expense = relationship("FuelExpense", back_populates="trip", uselist=False)


# ✅ Expense
class Expense(Base):
    __tablename__ = "expenses"

    id = Column(Integer, primary_key=True)
    trip_id = Column(Integer, ForeignKey("trips.id"))
    amount = Column(Float)
    description = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    timestamp = Column(DateTime, default=datetime.utcnow)
    is_deleted = Column(Boolean, default=False, server_default="false", nullable=False)

    trip = relationship("Trip", back_populates="expenses")


# ✅ Commission
class Commission(Base):
    __tablename__ = "commissions"

    id = Column(Integer, primary_key=True)
    trip_id = Column(Integer, ForeignKey("trips.id"))
    rate_percent = Column(Float)
    amount_paid = Column(Float)
    status = Column(Enum("pending", "paid", name="commission_status"), default="pending")

    trip = relationship("Trip", back_populates="commission")


class FuelExpense(Base):
    __tablename__ = "fuel_expenses"

    id = Column(Integer, primary_key=True)
    trip_id = Column(Integer, ForeignKey("trips.id"), unique=True, index=True)
    is_deleted = Column(Boolean, default=False, server_default="false", nullable=False)
    fuel_type = Column(Enum("diesel", "petrol", name="fuel_type"), nullable=False, default="diesel")
    price_per_litre = Column(Float, nullable=False)
    amount = Column(Float, nullable=False)
    litres = Column(Float, nullable=False)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    trip = relationship("Trip", back_populates="fuel_expense")
    updated_by_user = relationship("User")


class OwnerReconciliation(Base):
    __tablename__ = "owner_reconciliations"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "period_start", "period_end", name="uq_vehicle_period"),
    )

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    fuel_cost = Column(Float, default=0.0)
    extra_expenses = Column(Float, default=0.0)
    commission_adjustment = Column(Float, default=0.0)
    actual_payment = Column(Float, nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicle = relationship("Vehicle")


class DHLOrder(Base):
    __tablename__ = "dhl_orders"
    __table_args__ = (
        UniqueConstraint("ref_no", "truck_plate", "date", name="uq_dhl_ref_plate_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    ref_no = Column(String, nullable=False, index=True)
    invoice_no = Column(String, nullable=True)
    date = Column(Date, nullable=False, index=True)
    truck_plate = Column(String, nullable=False, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=True, index=True)
    distribution_cost = Column(Float, default=0.0)
    offloading_cost = Column(Float, default=0.0)
    total_revenue = Column(Float, default=0.0)
    description = Column(Text, nullable=True)
    lane_description = Column(Text, nullable=True)
    depot = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicle = relationship("Vehicle")


class DHLPayslip(Base):
    __tablename__ = "dhl_payslips"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "period_start", "period_end", name="uq_dhl_vehicle_period"),
    )

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    total_revenue = Column(Float, default=0.0)
    commission_rate = Column(Float, default=0.07)
    commission_amount = Column(Float, default=0.0)
    total_expenses = Column(Float, default=0.0)
    net_pay = Column(Float, default=0.0)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    vehicle = relationship("Vehicle")
    expenses = relationship("DHLPayslipExpense", back_populates="payslip", cascade="all, delete-orphan")
    document = relationship("DHLPayslipDocument", back_populates="payslip", uselist=False, cascade="all, delete-orphan")


class DHLPayslipExpense(Base):
    __tablename__ = "dhl_payslip_expenses"

    id = Column(Integer, primary_key=True, index=True)
    payslip_id = Column(Integer, ForeignKey("dhl_payslips.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    amount = Column(Float, default=0.0)

    payslip = relationship("DHLPayslip", back_populates="expenses")


class DHLPayslipDocument(Base):
    __tablename__ = "dhl_payslip_documents"

    id = Column(Integer, primary_key=True, index=True)
    payslip_id = Column(Integer, ForeignKey("dhl_payslips.id"), unique=True, nullable=False, index=True)
    pdf_bytes = Column(LargeBinary, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    payslip = relationship("DHLPayslip", back_populates="document")
