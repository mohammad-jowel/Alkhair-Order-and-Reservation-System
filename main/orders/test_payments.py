from decimal import Decimal
from unittest.mock import patch
import hashlib
import hmac
import json
import time

import stripe
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Account
from menu.models import MenuCategory, MenuItem
from orders.models import Order, OrderItem


@override_settings(STRIPE_SECRET_KEY='', STRIPE_WEBHOOK_SECRET='')
class StripePaymentTests(TestCase):
    payment_method = 'stripe'
    provider_payment_method = 'card'

    @classmethod
    def setUpTestData(cls):
        cls.customer = Account.objects.create_user(
            email='stripe_customer@example.com',
            password='CustomerPassword123!',
            full_name='Stripe Customer',
        )
        cls.other_customer = Account.objects.create_user(
            email='stripe_other@example.com',
            password='CustomerPassword123!',
            full_name='Other Customer',
        )
        cls.admin = Account.objects.create_user(
            email='stripe_admin@example.com', full_name='Payment Admin', role='admin',
        )
        category = MenuCategory.objects.create(category_name='Payment Test Menu')
        cls.item = MenuItem.objects.create(
            category=category,
            item_name='Test Shawarma',
            price=Decimal('15.25'),
        )

    def setUp(self):
        self.client.force_login(self.customer)

    def create_order(self, **overrides):
        values = {
            'account': self.customer,
            'order_type': 'takeaway',
            'payment_method': self.payment_method,
            'total_amount': Decimal('30.50'),
        }
        values.update(overrides)
        order = Order.objects.create(**values)
        OrderItem.objects.create(
            order=order, item=self.item, quantity=2, unit_price=Decimal('15.25'),
        )
        return order

    def test_old_simulation_endpoint_cannot_mark_an_order_paid(self):
        order = self.create_order(payment_method='sim_card')
        response = self.client.post(
            f'/orders/payment-simulation/{order.pk}/', {'simulation_result': 'success'},
        )
        self.assertEqual(response.status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')

    def test_payment_get_skips_the_intermediate_page_without_starting_checkout(self):
        order = self.create_order()
        with patch('stripe.StripeClient') as client_class:
            response = self.client.get(reverse('orders:payment', args=[order.pk]))
        self.assertRedirects(response, reverse('orders:order_detail', args=[order.pk]))
        client_class.assert_not_called()

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_payment_post_creates_hosted_test_checkout_from_saved_order_total(self):
        order = self.create_order()
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.create.return_value = stripe.checkout.Session.construct_from({
                'id': 'cs_test_created',
                'livemode': False,
                'payment_method_types': [self.provider_payment_method],
                'url': 'https://checkout.stripe.com/c/pay/cs_test_created',
            }, None)
            response = self.client.post(reverse('orders:payment', args=[order.pk]), {
                'amount': '1', 'simulation_result': 'success',
            })

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], 'https://checkout.stripe.com/c/pay/cs_test_created')
        params = sessions.create.call_args.args[0]
        self.assertEqual(params['mode'], 'payment')
        self.assertEqual(params.get('allowed_payment_method_types'), [self.provider_payment_method])
        self.assertNotIn('payment_method_types', params)
        self.assertEqual(params['client_reference_id'], str(order.pk))
        self.assertEqual(params['metadata'], {
            'order_id': str(order.pk), 'account_id': str(self.customer.pk),
        })
        self.assertEqual(params['line_items'][0]['price_data']['currency'], 'myr')
        self.assertEqual(params['line_items'][0]['price_data']['unit_amount'], 3050)
        self.assertEqual(params['line_items'][0]['quantity'], 1)
        self.assertIn('{CHECKOUT_SESSION_ID}', params['success_url'])
        self.assertEqual(sessions.create.call_args.kwargs['options'], {
            'idempotency_key': f'alkhair-order-v2-{order.pk}-initial',
        })
        order.refresh_from_db()
        self.assertEqual(order.stripe_checkout_session_id, 'cs_test_created')
        self.assertEqual(order.payment_status, 'pending')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_repeated_payment_posts_reuse_existing_open_checkout(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_existing')
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.retrieve.return_value = self.stripe_session(order)
            response = self.client.post(reverse('orders:payment', args=[order.pk]))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], 'https://checkout.stripe.com/c/pay/cs_test_existing')
        sessions.create.assert_not_called()
        sessions.retrieve.assert_called_once_with('cs_test_existing')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_return_from_stripe_verifies_payment_before_marking_paid(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_paid')
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.retrieve.return_value = self.stripe_session(
                order, status='complete', payment_status='paid', url=None,
            )
            response = self.client.get(reverse('orders:payment', args=[order.pk]), {
                'session_id': 'cs_test_paid',
            })
        self.assertRedirects(response, reverse('orders:order_detail', args=[order.pk]))
        sessions.retrieve.assert_called_once_with('cs_test_paid')
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'paid')
        self.assertEqual(order.order_status, 'pending')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_return_from_stripe_reconciles_payment_after_fulfillment_completed(self):
        order = self.create_order(
            order_status='completed', payment_status='pending',
            stripe_checkout_session_id='cs_test_completed_fulfillment',
        )
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.retrieve.return_value = self.stripe_session(
                order, status='complete', payment_status='paid', url=None,
            )
            response = self.client.get(reverse('orders:payment', args=[order.pk]), {
                'session_id': order.stripe_checkout_session_id,
            })

        self.assertRedirects(response, reverse('orders:order_detail', args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'paid')
        self.assertEqual(order.order_status, 'completed')
        sessions.retrieve.assert_called_once_with('cs_test_completed_fulfillment')
        sessions.create.assert_not_called()

    @override_settings(
        STRIPE_SECRET_KEY='sk_test_not_a_real_key',
        STRIPE_WEBHOOK_SECRET='whsec_test_only_fixture',
    )
    def test_signed_webhook_confirms_payment_without_customer_returning(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_webhook')
        payload, signature = self.webhook_payload(self.checkout_session(
            order, status='complete', payment_status='paid', url=None,
        ))
        client = Client(enforce_csrf_checks=True)
        for _ in range(2):
            response = client.post(
                '/orders/stripe/webhook/', payload, content_type='application/json',
                HTTP_STRIPE_SIGNATURE=signature,
            )
            self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'paid')
        self.assertEqual(order.order_status, 'pending')

    def webhook_payload(self, session, event_type='checkout.session.completed', **overrides):
        event = {
            'id': 'evt_test_fixture', 'object': 'event', 'livemode': False,
            'type': event_type, 'data': {'object': session},
        }
        event.update(overrides)
        payload = json.dumps(event).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(
            b'whsec_test_only_fixture', timestamp.encode() + b'.' + payload, hashlib.sha256,
        ).hexdigest()
        return payload, f't={timestamp},v1={signature}'

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_only_unpaid_active_stripe_orders_can_start_payment(self):
        cases = [
            {'payment_method': 'cash'},
            {'payment_method': 'sim_card'},
            {'payment_status': 'paid'},
            {'payment_status': 'not_required'},
            {'order_status': 'cancelled'},
            {'order_status': 'completed'},
        ]
        with patch('stripe.StripeClient') as client_class:
            for values in cases:
                with self.subTest(values=values):
                    order = self.create_order(**values)
                    response = self.client.post(reverse('orders:payment', args=[order.pk]))
                    self.assertRedirects(
                        response, reverse('orders:order_detail', args=[order.pk]),
                        fetch_redirect_response=False,
                    )
            client_class.assert_not_called()

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_unpaid_stripe_order_detail_offers_post_payment_retry(self):
        order = self.create_order()
        response = self.client.get(reverse('orders:order_detail', args=[order.pk]))
        payment_url = reverse('orders:payment', args=[order.pk])
        content = response.content.decode()
        self.assertTrue(f'<form method="post" action="{payment_url}"' in content,
                        'Retry payment must use a POST form, not another review page.')
        self.assertNotContains(response, f'<a href="{payment_url}"')
        self.assertContains(response, 'Continue to test payment')

    @override_settings(
        STRIPE_SECRET_KEY='sk_test_not_a_real_key',
        STRIPE_WEBHOOK_SECRET='whsec_test_only_fixture',
    )
    def test_expired_checkout_webhook_marks_unpaid_order_failed(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_expired')
        payload, signature = self.webhook_payload(
            self.checkout_session(order, status='expired', url=None),
            event_type='checkout.session.expired',
        )
        response = self.client.post(
            reverse('orders:stripe_webhook'), payload, content_type='application/json',
            HTTP_STRIPE_SIGNATURE=signature,
        )
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'failed')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_expired_checkout_can_be_retried_with_a_new_idempotency_key(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_expired', payment_status='failed')
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.retrieve.return_value = self.stripe_session(order, status='expired', url=None)
            sessions.create.return_value = self.stripe_session(
                order, id='cs_test_retry', url='https://checkout.stripe.com/c/pay/cs_test_retry',
            )
            response = self.client.post(reverse('orders:payment', args=[order.pk]))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(sessions.create.call_args.kwargs['options']['idempotency_key'],
                         f'alkhair-order-v2-{order.pk}-cs_test_expired')
        order.refresh_from_db()
        self.assertEqual(order.stripe_checkout_session_id, 'cs_test_retry')
        self.assertEqual(order.payment_status, 'pending')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_order_cancellation_expires_stripe_checkout_in_every_update_path(self):
        for endpoint in ('cancel_order', 'order_detail', 'manage_orders'):
            with self.subTest(endpoint=endpoint):
                self.client.force_login(self.customer if endpoint == 'cancel_order' else self.admin)
                order = self.create_order(stripe_checkout_session_id=f'cs_test_cancel_{endpoint}')
                url = reverse('orders:manage_orders') if endpoint == 'manage_orders' else reverse(
                    'orders:' + endpoint, args=[order.pk],
                )
                with patch('stripe.StripeClient') as client_class:
                    sessions = client_class.return_value.v1.checkout.sessions
                    sessions.retrieve.return_value = self.stripe_session(order)
                    sessions.expire.return_value = self.stripe_session(order, status='expired', url=None)
                    response = self.client.post(url, {
                        'order_id': order.pk, 'order_status': 'cancelled', 'payment_status': 'pending',
                    })
                self.assertEqual(response.status_code, 302)
                sessions.expire.assert_called_once_with(order.stripe_checkout_session_id)
                order.refresh_from_db()
                self.assertEqual(order.order_status, 'cancelled')
                self.assertEqual(order.payment_status, 'not_required')

    def test_order_detail_cannot_reopen_cancelled_stripe_order(self):
        self.client.force_login(self.admin)
        for new_status, _ in Order.ORDER_STATUS_CHOICES:
            if new_status == 'cancelled':
                continue
            with self.subTest(new_status=new_status):
                order = self.create_order(
                    order_status='cancelled', payment_status='not_required',
                    stripe_checkout_session_id=f'cs_test_cancelled_detail_{new_status}',
                )
                with patch('stripe.StripeClient') as client_class:
                    response = self.client.post(reverse('orders:order_detail', args=[order.pk]), {
                        'order_status': new_status, 'payment_status': 'pending',
                    }, follow=True)

                order.refresh_from_db()
                self.assertEqual(order.order_status, 'cancelled')
                self.assertEqual(order.payment_status, 'not_required')
                self.assertContains(response, 'Cancelled Stripe orders cannot change fulfillment status.')
                client_class.assert_not_called()

    def test_manage_orders_cannot_reopen_cancelled_stripe_order(self):
        self.client.force_login(self.admin)
        for new_status, _ in Order.ORDER_STATUS_CHOICES:
            if new_status == 'cancelled':
                continue
            with self.subTest(new_status=new_status):
                order = self.create_order(
                    order_status='cancelled', payment_status='not_required',
                    stripe_checkout_session_id=f'cs_test_cancelled_manage_{new_status}',
                )
                with patch('stripe.StripeClient') as client_class:
                    response = self.client.post(reverse('orders:manage_orders'), {
                        'order_id': order.pk, 'order_status': new_status, 'payment_status': 'pending',
                    }, follow=True)

                order.refresh_from_db()
                self.assertEqual(order.order_status, 'cancelled')
                self.assertEqual(order.payment_status, 'not_required')
                self.assertContains(response, 'Cancelled Stripe orders cannot change fulfillment status.')
                client_class.assert_not_called()

    def test_admin_cannot_manually_override_stripe_payment_status(self):
        self.client.force_login(self.admin)
        for endpoint in ('order_detail', 'manage_orders'):
            with self.subTest(endpoint=endpoint):
                order = self.create_order()
                url = reverse('orders:manage_orders') if endpoint == 'manage_orders' else reverse(
                    'orders:order_detail', args=[order.pk],
                )
                response = self.client.post(url, {
                    'order_id': order.pk, 'order_status': 'preparing', 'payment_status': 'paid',
                })
                self.assertEqual(response.status_code, 302)
                order.refresh_from_db()
                self.assertEqual(order.payment_status, 'pending')
                self.assertEqual(order.order_status, 'preparing')

    def test_payment_is_private_to_the_order_owner(self):
        order = self.create_order()
        url = reverse('orders:payment', args=[order.pk])
        self.client.logout()
        for method in (self.client.get, self.client.post):
            self.assertEqual(method(url).status_code, 302)
        for account in (self.other_customer, self.admin):
            self.client.force_login(account)
            for method in (self.client.get, self.client.post):
                self.assertEqual(method(url).status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')

    def test_starting_checkout_requires_csrf(self):
        order = self.create_order()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.customer)
        response = client.post(reverse('orders:payment', args=[order.pk]))
        self.assertEqual(response.status_code, 403)
        order.refresh_from_db()
        self.assertIsNone(order.stripe_checkout_session_id)

    def test_missing_or_live_api_keys_cannot_start_checkout(self):
        order = self.create_order()
        for key in ('', 'sk_live_not_a_real_key', 'rk_live_not_a_real_key'):
            with self.subTest(key_type=key.split('_')[:2]), self.settings(STRIPE_SECRET_KEY=key):
                with patch('stripe.StripeClient') as client_class:
                    response = self.client.post(reverse('orders:payment', args=[order.pk]), follow=True)
                self.assertContains(response, 'Unable to start Stripe test checkout.')
                client_class.assert_not_called()
                order.refresh_from_db()
                self.assertEqual(order.payment_status, 'pending')
                self.assertIsNone(order.stripe_checkout_session_id)

    def test_forged_return_session_cannot_confirm_payment(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_saved')
        with patch('stripe.StripeClient') as client_class:
            response = self.client.get(reverse('orders:payment', args=[order.pk]), {
                'session_id': 'cs_test_someone_else',
            })
        self.assertEqual(response.status_code, 404)
        client_class.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')

    def test_mismatched_provider_session_cannot_confirm_payment(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_saved')
        cases = [
            {'id': 'cs_test_different'},
            {'livemode': True},
            {'mode': 'subscription'},
            {'currency': 'usd'},
            {'amount_total': 1},
            {'client_reference_id': 'another-order'},
            {'metadata': {'order_id': str(order.pk), 'account_id': str(self.other_customer.pk)}},
            {'metadata': {'order_id': 'another-order', 'account_id': str(self.customer.pk)}},
        ]
        with self.settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key'):
            for values in cases:
                with self.subTest(values=values), patch('stripe.StripeClient') as client_class:
                    client_class.return_value.v1.checkout.sessions.retrieve.return_value = self.stripe_session(
                        order, status='complete', payment_status='paid', **values,
                    )
                    response = self.client.get(reverse('orders:payment', args=[order.pk]), {
                        'session_id': order.stripe_checkout_session_id,
                    }, follow=True)
                self.assertContains(response, 'Unable to verify the Stripe test payment.')
                order.refresh_from_db()
                self.assertEqual(order.payment_status, 'pending')

    def test_leaving_checkout_does_not_mark_payment_failed(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_saved')
        with patch('stripe.StripeClient') as client_class:
            response = self.client.get(reverse('orders:payment', args=[order.pk]), {'cancelled': '1'})
        self.assertRedirects(response, reverse('orders:order_detail', args=[order.pk]))
        client_class.assert_not_called()
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')
        self.assertEqual(order.order_status, 'pending')

    def test_webhook_rejects_invalid_signatures(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_webhook')
        payload, signature = self.webhook_payload(self.checkout_session(
            order, status='complete', payment_status='paid',
        ))
        with self.settings(
            STRIPE_SECRET_KEY='sk_test_not_a_real_key',
            STRIPE_WEBHOOK_SECRET='whsec_test_only_fixture',
        ):
            for invalid_signature in ('', signature + 'invalid'):
                response = self.client.post(
                    reverse('orders:stripe_webhook'), payload, content_type='application/json',
                    HTTP_STRIPE_SIGNATURE=invalid_signature,
                )
                self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')

    def test_gateway_errors_leave_checkout_unpaid(self):
        order = self.create_order(stripe_checkout_session_id='cs_test_saved')
        with self.settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key'):
            with patch('stripe.StripeClient') as client_class:
                sessions = client_class.return_value.v1.checkout.sessions
                sessions.retrieve.side_effect = stripe.APIConnectionError('Test connection failure')
                url = reverse('orders:payment', args=[order.pk])
                self.assertContains(self.client.post(url, follow=True), 'Unable to start Stripe test checkout.')
                self.assertContains(self.client.get(url, {
                    'session_id': order.stripe_checkout_session_id,
                }, follow=True), 'Unable to verify the Stripe test payment.')
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'pending')

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_place_order_gateway_failure_saves_one_order_for_payment_retry(self):
        session = self.client.session
        session['cart'] = {str(self.item.pk): 2}
        session.save()
        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.create.side_effect = stripe.APIConnectionError('Test connection failure')
            response = self.client.post(reverse('orders:checkout'), {
                'order_type': 'takeaway', 'payment_method': self.payment_method,
            }, follow=True)
            order = Order.objects.get(account=self.customer)
            self.assertEqual(response.redirect_chain, [
                (reverse('orders:order_detail', args=[order.pk]), 302),
            ])
            self.assertContains(response, 'Your order is saved and remains unpaid.')
            self.assertEqual(order.payment_status, 'pending')
            self.assertIsNone(order.stripe_checkout_session_id)
            self.assertEqual(sessions.create.call_count, 1)

            sessions.create.side_effect = None
            sessions.create.return_value = stripe.checkout.Session.construct_from({
                'id': 'cs_test_recovered', 'livemode': False,
                'url': 'https://checkout.stripe.com/c/pay/cs_test_recovered',
            }, None)
            retry = self.client.post(reverse('orders:payment', args=[order.pk]))
        self.assertEqual(retry.status_code, 303)
        self.assertEqual(Order.objects.filter(account=self.customer).count(), 1)
        self.assertFalse(self.client.session.get('cart'))
        order.refresh_from_db()
        self.assertEqual(order.stripe_checkout_session_id, 'cs_test_recovered')

    def test_unverified_checkout_cannot_be_cancelled_in_any_update_path(self):
        with self.settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key'):
            for endpoint in ('cancel_order', 'order_detail', 'manage_orders'):
                with self.subTest(endpoint=endpoint):
                    self.client.force_login(self.customer if endpoint == 'cancel_order' else self.admin)
                    order = self.create_order(stripe_checkout_session_id=f'cs_test_error_{endpoint}')
                    url = reverse('orders:manage_orders') if endpoint == 'manage_orders' else reverse(
                        'orders:' + endpoint, args=[order.pk],
                    )
                    with patch('stripe.StripeClient') as client_class:
                        client_class.return_value.v1.checkout.sessions.retrieve.side_effect = stripe.APIConnectionError(
                            'Test connection failure',
                        )
                        response = self.client.post(url, {
                            'order_id': order.pk, 'order_status': 'cancelled', 'payment_status': 'pending',
                        }, follow=True)
                    self.assertContains(response, 'Unable to close Stripe checkout.')
                    order.refresh_from_db()
                    self.assertEqual(order.order_status, 'pending')
                    self.assertEqual(order.payment_status, 'pending')

    def test_legacy_simulated_methods_are_rejected_for_new_orders(self):
        session = self.client.session
        session['cart'] = {str(self.item.pk): 1}
        session.save()
        for payment_method in ('sim_card', 'sim_banking', 'sim_ewallet'):
            response = self.client.post(reverse('orders:checkout'), {
                'order_type': 'takeaway', 'payment_method': payment_method,
            })
            self.assertEqual(response.status_code, 302)
        self.assertFalse(Order.objects.filter(account=self.customer).exists())
        self.assertTrue(self.client.session.get('cart'))

    def test_paid_stripe_order_does_not_offer_customer_cancellation(self):
        order = self.create_order(payment_status='paid')
        for url in (reverse('orders:order_detail', args=[order.pk]), reverse('orders:my_orders')):
            response = self.client.get(url)
            self.assertNotContains(response, f'action="{reverse("orders:cancel_order", args=[order.pk])}"')
        self.client.post(reverse('orders:cancel_order', args=[order.pk]))
        order.refresh_from_db()
        self.assertEqual(order.order_status, 'pending')
        self.assertEqual(order.payment_status, 'paid')

    def stripe_session(self, order, **overrides):
        return stripe.checkout.Session.construct_from(self.checkout_session(order, **overrides), None)

    def checkout_session(self, order, **overrides):
        session = {
            'id': order.stripe_checkout_session_id,
            'object': 'checkout.session',
            'livemode': False,
            'mode': 'payment',
            'status': 'open',
            'payment_status': 'unpaid',
            'payment_method_types': [self.provider_payment_method],
            'currency': 'myr',
            'amount_total': 3050,
            'client_reference_id': str(order.pk),
            'metadata': {'order_id': str(order.pk), 'account_id': str(order.account_id)},
            'url': 'https://checkout.stripe.com/c/pay/' + order.stripe_checkout_session_id,
        }
        session.update(overrides)
        return session

    @override_settings(STRIPE_SECRET_KEY='sk_test_not_a_real_key')
    def test_place_order_redirects_directly_to_stripe_and_keeps_payment_pending(self):
        session = self.client.session
        session['cart'] = {str(self.item.pk): 2}
        session.save()

        with patch('stripe.StripeClient') as client_class:
            sessions = client_class.return_value.v1.checkout.sessions
            sessions.create.return_value = stripe.checkout.Session.construct_from({
                'id': 'cs_test_direct', 'livemode': False,
                'payment_method_types': [self.provider_payment_method],
                'url': 'https://checkout.stripe.com/c/pay/cs_test_direct',
            }, None)
            response = self.client.post(reverse('orders:checkout'), {
                'order_type': 'takeaway',
                'payment_method': self.payment_method,
                'total_amount': '0.01',
            })

        order = Order.objects.filter(account=self.customer).first()
        self.assertIsNotNone(order, 'Stripe checkout must create an order.')
        self.assertEqual(order.total_amount, Decimal('30.50'))
        self.assertEqual(order.payment_method, self.payment_method)
        self.assertEqual(order.payment_status, 'pending')
        self.assertEqual(order.order_status, 'pending')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response['Location'], 'https://checkout.stripe.com/c/pay/cs_test_direct')
        self.assertEqual(order.stripe_checkout_session_id, 'cs_test_direct')
        self.assertEqual(sessions.create.call_args.args[0]['allowed_payment_method_types'],
                         [self.provider_payment_method])
        self.assertFalse(self.client.session.get('cart'))


class StripeFpxPaymentTests(StripePaymentTests):
    """FPX must satisfy the same ownership, verification and cancellation rules."""
    payment_method = 'stripe_fpx'
    provider_payment_method = 'fpx'

    def test_fpx_checkout_lists_banking_without_an_intermediate_page(self):
        session = self.client.session
        session['cart'] = {str(self.item.pk): 1}
        session.save()
        cart = self.client.get(reverse('orders:cart_view'))
        self.assertContains(cart, 'Online Banking / FPX (Stripe Test Mode)')
        self.assertContains(cart, 'value="stripe_fpx"')
        self.assertContains(cart, 'FPX test bank')

        order = self.create_order()
        response = self.client.get(reverse('orders:payment', args=[order.pk]))
        self.assertRedirects(response, reverse('orders:order_detail', args=[order.pk]))
        detail = self.client.get(reverse('orders:order_detail', args=[order.pk]))
        self.assertContains(detail, order.get_payment_method_display())
