"""After a paid upgrade the account holder gets the invoice by email, once."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.owner import AccountType, Owner, OwnerRole


def _at(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 15, 0, tzinfo=timezone.utc).timestamp())


PAID_INVOICE = {
    "number": "SZP-0001",
    "status": "paid",
    "amount_paid": 1299,
    "amount_due": 1299,
    "currency": "cad",
    "created": _at(2026, 12, 21),
    "status_transitions": {"paid_at": _at(2026, 12, 21)},
    "hosted_invoice_url": "https://invoice.stripe.test/i/first",
    "invoice_pdf": "https://pay.stripe.test/invoice/first/pdf",
    "lines": {"data": [{"period": {"start": _at(2026, 12, 21), "end": _at(2027, 1, 21)}}]},
}


@pytest.fixture()
def test_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def sent_emails(monkeypatch):
    sent: list[dict] = []

    def _send(**kwargs):
        sent.append(kwargs)
        return {"sent": True, "delivery": "resend", "reason": None}

    monkeypatch.setattr("app.services.email_service._send_resend_email", _send)
    return sent


@pytest.fixture()
def stripe_calls(monkeypatch):
    calls: list[tuple[str, str]] = []

    class _Invoice:
        @staticmethod
        def retrieve(invoice_id):
            calls.append(("invoice", invoice_id))
            return dict(PAID_INVOICE, id=invoice_id)

    class _Subscription:
        @staticmethod
        def retrieve(subscription_id):
            calls.append(("subscription", subscription_id))
            return {"id": subscription_id, "latest_invoice": "in_test_latest"}

    class _Stripe:
        Invoice = _Invoice
        Subscription = _Subscription

    monkeypatch.setattr("app.services.subscription_service._stripe_client", lambda: _Stripe())
    return calls


def _owner(db) -> Owner:
    owner = Owner(
        email=f"upgrade-{uuid.uuid4().hex[:8]}@example.com",
        username=f"upgrade_{uuid.uuid4().hex[:8]}",
        zone_id=f"Network-{uuid.uuid4().hex[:6].upper()}",
        first_name="Avery",
        last_name="Stone",
        account_type=AccountType.EXCLUSIVE,
        role=OwnerRole.USER,
        hashed_password="hash:OldPassword1",
        api_key=uuid.uuid4().hex,
        address="101 Main St",
        active=True,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    db.add(owner)
    db.commit()
    return owner


def test_invoice_email_shows_the_invoice_and_its_links(stripe_calls, sent_emails):
    from app.services.subscription_service import email_checkout_invoice

    email_checkout_invoice(
        to_email="avery@example.com",
        first_name="Avery",
        plan_key="enhanced",
        billing_interval="monthly",
        invoice="in_test_first",
        subscription_id="sub_test",
    )

    assert stripe_calls == [("invoice", "in_test_first")]
    assert len(sent_emails) == 1
    email = sent_emails[0]
    assert email["to_email"] == "avery@example.com"
    assert email["subject"] == "Your Safe Zone Patrol invoice SZP-0001"
    assert email["idempotency_key"] == "szp-invoice-in_test_first"
    plain = email["plain"]
    assert "Hello Avery," in plain
    assert "Thank you for upgrading to Individual Pro. Here is your invoice." in plain
    assert "Invoice number: SZP-0001" in plain
    assert "Date: December 21, 2026" in plain
    assert "Plan: Individual Pro, billed monthly" in plain
    assert "Billing period: December 21, 2026 to January 21, 2027" in plain
    assert "Amount paid: $12.99 CAD" in plain
    assert "View your invoice: https://invoice.stripe.test/i/first" in plain
    assert "Download the PDF: https://pay.stripe.test/invoice/first/pdf" in plain
    assert 'href="https://invoice.stripe.test/i/first"' in email["html"]
    assert "$12.99 CAD" in email["html"]


def test_without_an_invoice_on_the_session_the_latest_one_is_sent(stripe_calls, sent_emails):
    from app.services.subscription_service import email_checkout_invoice

    email_checkout_invoice(
        to_email="avery@example.com",
        first_name="",
        plan_key="private_plus",
        billing_interval="annual",
        invoice=None,
        subscription_id="sub_test",
    )

    assert stripe_calls == [("subscription", "sub_test"), ("invoice", "in_test_latest")]
    assert sent_emails[0]["idempotency_key"] == "szp-invoice-in_test_latest"
    assert "Hello there," in sent_emails[0]["plain"]
    assert "Plan: Family, billed yearly" in sent_emails[0]["plain"]


def test_an_upgrade_emails_its_invoice_once(test_db, monkeypatch):
    from app.services import subscription_service

    queued: list[dict] = []
    monkeypatch.setattr(
        subscription_service,
        "_email_checkout_invoice_in_background",
        lambda **details: queued.append(details),
    )
    monkeypatch.setattr(
        "app.services.settings_change_notice.notify_settings_change",
        lambda *_args, **_kwargs: None,
    )
    owner = _owner(test_db)
    checkout = {
        "metadata": {"owner_id": str(owner.id), "plan_key": "enhanced", "billing_interval": "monthly"},
        "customer": "cus_test",
        "subscription": "sub_test",
        "invoice": "in_test_first",
    }

    # Stripe's webhook and the return page both apply the same checkout.
    subscription_service.apply_checkout_completed(test_db, checkout)
    subscription_service.apply_checkout_completed(test_db, checkout)

    assert queued == [
        {
            "to_email": owner.email,
            "first_name": "Avery",
            "plan_key": "enhanced",
            "billing_interval": "monthly",
            "invoice": "in_test_first",
            "subscription_id": "sub_test",
        }
    ]
    assert owner.account_type == AccountType.ENHANCED

    # A later checkout starts a new subscription, which has its own invoice.
    subscription_service.apply_checkout_completed(
        test_db,
        dict(checkout, subscription="sub_test_2", invoice="in_test_second"),
    )
    assert [item["invoice"] for item in queued] == ["in_test_first", "in_test_second"]


def test_a_failed_invoice_email_does_not_fail_the_upgrade(monkeypatch, caplog):
    from app.services import subscription_service

    def _broken(**_details):
        raise RuntimeError("Stripe is down")

    monkeypatch.setattr(subscription_service, "email_checkout_invoice", _broken)
    with caplog.at_level(logging.ERROR, logger="app.services.subscription_service"):
        thread = subscription_service._email_checkout_invoice_in_background(
            to_email="avery@example.com",
            first_name="Avery",
            plan_key="enhanced",
            billing_interval="monthly",
            invoice="in_test_first",
            subscription_id="sub_test",
        )
        thread.join(timeout=5)
    assert "Invoice email failed for subscription sub_test" in caplog.text


def test_resend_receives_the_idempotency_key(monkeypatch):
    from app.core.config import settings
    from app.services import email_service

    posted: list[dict] = []

    class _Response:
        status_code = 200
        text = ""

    def _post(url, *, headers, json, timeout):
        posted.append({"url": url, "headers": headers, "json": json})
        return _Response()

    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_local_test_only")
    monkeypatch.setattr("httpx.post", _post)
    common = dict(to_email="avery@example.com", subject="Invoice", plain="p", html="<p>p</p>", code="", log_label="test")

    assert email_service._send_resend_email(**common, idempotency_key="szp-invoice-in_1")["sent"] is True
    assert email_service._send_resend_email(**common)["sent"] is True

    assert posted[0]["headers"]["Idempotency-Key"] == "szp-invoice-in_1"
    assert "Idempotency-Key" not in posted[1]["headers"]
