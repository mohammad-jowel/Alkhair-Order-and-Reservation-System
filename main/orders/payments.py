"""Stripe Checkout helpers. This demonstration deliberately rejects live keys."""
from urllib.parse import urlsplit

import stripe
from django.conf import settings


class PaymentError(Exception):
    """A payment cannot safely proceed; the order must remain unpaid."""


def stripe_configured():
    return settings.STRIPE_SECRET_KEY.startswith(('sk_test_', 'rk_test_'))


def get_stripe_client():
    if not stripe_configured():
        raise PaymentError('Stripe test payments are not configured yet.')
    return stripe.StripeClient(
        settings.STRIPE_SECRET_KEY,
        http_client=stripe.RequestsClient(timeout=10),
        max_network_retries=1,
    )


def create_checkout_session(order, return_url):
    if not order.can_pay_online:
        return None
    client = get_stripe_client()
    previous_session_id = order.stripe_checkout_session_id
    if previous_session_id:
        existing = client.v1.checkout.sessions.retrieve(previous_session_id).to_dict()
        validate_checkout_session(order, existing)
        if existing.get('status') == 'open':
            return checkout_url(existing)
        if existing.get('status') == 'complete':
            record_checkout_result(order, existing)
            return None
        if existing.get('status') != 'expired':
            raise PaymentError('This checkout cannot be retried yet.')
    # Version the key so the new parameters do not replay rejected legacy requests.
    session = client.v1.checkout.sessions.create({
        'mode': 'payment',
        'ui_mode': 'hosted_page',
        'allowed_payment_method_types': ['fpx'] if order.payment_method == 'stripe_fpx' else ['card'],
        'client_reference_id': str(order.pk),
        'metadata': {'order_id': str(order.pk), 'account_id': str(order.account_id)},
        'line_items': [{
            'price_data': {
                'currency': 'myr',
                'unit_amount': int(order.total_amount * 100),
                'product_data': {'name': f'Restoran Alkhair Order #{order.pk}'},
            },
            'quantity': 1,
        }],
        'success_url': return_url + '?session_id={CHECKOUT_SESSION_ID}',
        'cancel_url': return_url + '?cancelled=1',
        'adaptive_pricing': {'enabled': False},
        'allow_promotion_codes': False,
        'automatic_tax': {'enabled': False},
    }, options={'idempotency_key': f'alkhair-order-v2-{order.pk}-{previous_session_id or "initial"}'}).to_dict()
    url = checkout_url(session)
    order.stripe_checkout_session_id = session['id']
    order.payment_status = 'pending'
    order.save(update_fields=['stripe_checkout_session_id', 'payment_status'])
    return url


def checkout_url(session):
    url = session.get('url') or ''
    if (session.get('livemode') is not False
            or not session.get('id', '').startswith('cs_test_')
            or urlsplit(url).scheme != 'https'
            or urlsplit(url).netloc != 'checkout.stripe.com'):
        raise PaymentError('Stripe did not return a valid test checkout.')
    return url


def validate_checkout_session(order, session):
    """Bind a provider response to the saved order, owner, currency and amount."""
    metadata = session.get('metadata') or {}
    if (not order.is_stripe_payment
            or not order.stripe_checkout_session_id
            or session.get('id') != order.stripe_checkout_session_id
            or session.get('livemode') is not False
            or session.get('mode') != 'payment'
            or session.get('currency') != 'myr'
            or session.get('amount_total') != int(order.total_amount * 100)
            or session.get('client_reference_id') != str(order.pk)
            or metadata.get('order_id') != str(order.pk)
            or metadata.get('account_id') != str(order.account_id)):
        raise PaymentError('Stripe checkout does not match this order.')


def record_checkout_result(order, session):
    """Call with the order row locked; duplicate notifications are harmless."""
    validate_checkout_session(order, session)
    if order.order_status == 'cancelled' or order.payment_status == 'not_required':
        return False
    if session.get('status') == 'complete' and session.get('payment_status') == 'paid':
        if order.payment_status != 'paid':
            order.payment_status = 'paid'
            order.save(update_fields=['payment_status'])
        return True
    if session.get('status') == 'expired' and order.payment_status != 'paid':
        order.payment_status = 'failed'
        order.save(update_fields=['payment_status'])
    return False


def close_checkout_for_cancellation(order):
    """Call with the order locked. A live checkout must close before cancellation."""
    if not order.is_stripe_payment:
        return True
    if order.payment_status == 'paid':
        return False
    if not order.stripe_checkout_session_id:
        return True
    sessions = get_stripe_client().v1.checkout.sessions
    session = sessions.retrieve(order.stripe_checkout_session_id).to_dict()
    validate_checkout_session(order, session)
    if session.get('status') == 'complete':
        record_checkout_result(order, session)
        return False
    if session.get('status') == 'open':
        session = sessions.expire(order.stripe_checkout_session_id).to_dict()
        validate_checkout_session(order, session)
    if session.get('status') != 'expired':
        raise PaymentError('Stripe checkout could not be closed. Try again later.')
    return True
