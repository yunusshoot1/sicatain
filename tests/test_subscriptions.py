import unittest
from datetime import date, datetime
from urllib.parse import unquote
from unittest.mock import Mock, patch

from flask import Flask, render_template

from app.routes import main_bp
from app.subscriptions import (
    build_subscription_whatsapp_link,
    build_subscription_payment_link,
    normalize_whatsapp_phone,
    renewed_due_date,
    subscription_state,
    validate_reminder_email,
    validate_subscription_details,
)


class SubscriptionLogicTest(unittest.TestCase):
    def test_renewal_accumulates_early_and_on_due_date(self):
        due_date = date(2026, 1, 31)
        self.assertEqual(
            renewed_due_date(due_date, 30, date(2026, 1, 26)),
            date(2026, 3, 2),
        )
        self.assertEqual(
            renewed_due_date(due_date, 30, due_date),
            date(2026, 3, 2),
        )

    def test_late_renewal_starts_from_confirmation_date(self):
        self.assertEqual(
            renewed_due_date(date(2026, 1, 31), 30, date(2026, 2, 1)),
            date(2026, 3, 3),
        )

    def test_due_date_boundary_locks_on_due_date_and_warns_five_days_before(self):
        today = date(2026, 4, 10)
        due_soon = subscription_state(
            {'due_on': date(2026, 4, 15), 'payment_status': 'paid'},
            today,
        )
        due_today = subscription_state(
            {'due_on': today, 'payment_status': 'paid'},
            today,
        )
        self.assertTrue(due_soon['is_due_soon'])
        self.assertFalse(due_soon['is_locked'])
        self.assertEqual(due_soon['days_remaining'], 5)
        self.assertEqual(due_soon['payment_status_label'], 'Belum Dibayar')
        self.assertTrue(due_today['is_locked'])
        self.assertEqual(due_today['payment_status_label'], 'Terlambat')

    def test_whatsapp_phone_normalization_and_reminder_url(self):
        self.assertEqual(normalize_whatsapp_phone('0812-3456-7890'), '6281234567890')
        link = build_subscription_whatsapp_link(
            '6281234567890', 'Toko Contoh', date(2026, 4, 15),
            125000, date(2026, 4, 10),
        )
        self.assertTrue(link.startswith('https://wa.me/6281234567890?text='))
        self.assertIn('5%20hari', link)
        with self.assertRaises(ValueError):
            normalize_whatsapp_phone('12345')

    def test_locked_page_whatsapp_message_is_prefilled_for_the_site_owner(self):
        link = build_subscription_payment_link(
            '6285934865713', 'Pemilik Toko', 'Toko Contoh',
            date(2026, 12, 12), 35000,
        )
        self.assertTrue(link.startswith('https://wa.me/6285934865713?text='))
        self.assertIn('Saya akan melakukan pembayaran', unquote(link))
        self.assertIn('Toko Contoh', unquote(link))
        self.assertIn('Rp 35.000', unquote(link))

    def test_subscription_form_validation_rejects_due_date_before_start(self):
        with self.assertRaisesRegex(ValueError, 'Tanggal jatuh tempo'):
            validate_subscription_details(
                '2026-04-10', '2026-04-09', '100000', '30', '081234567890'
            )

    def test_reminder_email_is_trimmed_and_validated(self):
        self.assertEqual(
            validate_reminder_email(' owner@example.com '),
            'owner@example.com',
        )
        with self.assertRaisesRegex(ValueError, 'Email penerima'):
            validate_reminder_email('bukan-email')

    def test_expired_subscription_redirects_all_authenticated_admin_routes(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with patch(
            'app.routes.get_subscription_for_owner',
            return_value={'due_on': date(2026, 4, 9)},
        ), patch('app.routes.subscription_is_locked', return_value=True):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({'user_id': 10, 'role': 'admin'})
                response = client.get('/dashboard')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/subscription-locked')

    def test_locked_page_shows_payment_details_without_dashboard_navigation(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.config['SUBSCRIPTION_PAYMENT_INSTRUCTIONS'] = 'Hubungi administrator.'
        app.config['SUBSCRIPTION_ADMIN_WHATSAPP'] = '6285934865713'
        app.register_blueprint(main_bp)
        subscription = {
            'owner_id': 10, 'whatsapp_phone': '6281234567890',
            'started_on': date(2026, 1, 1), 'due_on': date(2026, 1, 31),
            'amount': 100000, 'payment_status': 'unpaid', 'period_days': 30,
            'store_name': 'Toko Contoh', 'customer_name': 'Pemilik Toko',
        }
        cursor = Mock()
        cursor.fetchone.return_value = subscription
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.get_subscription_for_owner', return_value=subscription), \
                patch('app.routes.subscription_is_locked', return_value=True):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({'user_id': 10, 'role': 'admin'})
                response = client.get('/subscription-locked')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('Toko Contoh', page)
        self.assertIn('Informasi pembayaran', page)
        self.assertIn('https://wa.me/6285934865713?text=', page)
        self.assertIn('Hubungi Pemilik Website via WhatsApp', page)
        self.assertLess(page.index('class="subscription-hero"'), page.index('class="brand-logo"'))
        self.assertLess(page.index('class="brand-logo"'), page.index('class="lock-icon"'))
        self.assertNotIn('Dashboard', page)

    def test_system_user_template_renders_subscription_controls_and_history(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        user = {
            'id': 12, 'username': 'toko', 'nama_lengkap': 'Pemilik Toko',
            'role': 'admin', 'owner_id': 12, 'owner_name': None,
            'is_active': 1, 'access_active': 1, 'active_from': None,
            'active_until': None, 'duration_days': None, 'created_at': None,
            'store_name': 'Toko Contoh', 'whatsapp_phone': '6281234567890',
            'started_on': date(2026, 1, 1), 'due_on': date(2026, 1, 31),
            'amount': 100000, 'amount_display': 'Rp 100.000',
            'period_days': 30, 'payment_status': 'unpaid',
            'payment_status_label': 'Belum Dibayar',
            'service_status_label': 'Aktif', 'is_locked': False,
            'is_due_soon': False, 'days_remaining': 10, 'whatsapp_link': None,
            'reminder_email': 'owner@example.com',
            'reminder_history': [{
                'id': 8, 'due_on': date(2026, 1, 31),
                'recipient_email': 'owner@example.com',
                'status': 'failed', 'attempt_count': 2,
                'last_error': 'SMTP unavailable',
                'created_at': datetime(2026, 1, 26, 10, 0),
                'sent_at': None,
                'log_source': 'notification',
                'reminder_type': 'subscription_saved',
                'retry_allowed': True,
            }],
            'renewals': [{
                'confirmed_on': date(2025, 12, 31), 'period_days': 30,
                'old_due_on': date(2025, 12, 31), 'new_due_on': date(2026, 1, 30),
                'amount_display': 'Rp 100.000', 'payment_reference': 'TRX-1',
                'confirmed_by_name': 'Super Admin',
            }],
        }

        with app.test_request_context('/system-users'):
            response = render_template(
                'system_users.html',
                users=[user], admins=[], filters={
                    'search': '', 'role': '', 'status': '', 'sort': 'newest',
                },
                page=1, pages=1, total=1, csrf_token='test-token',
            )

        self.assertIn('Konfirmasi pembayaran', response)
        self.assertIn('TRX-1', response)
        self.assertIn('subscription_update', response)
        self.assertIn('Email Penerima Notifikasi', response)
        self.assertIn('subscription_email_retry', response)
        self.assertIn('owner@example.com', response)
        self.assertNotIn('name="duration_days"', response)
        self.assertNotIn('data-duration-value="7"', response)

    def test_super_admin_confirmation_records_and_accumulates_payment_once(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = (
            [{'Field': 'present'}] * 6
            + [
                {'due_on': date(2026, 1, 31), 'amount': 100000},
                None,
            ]
        )
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.jakarta_today', return_value=date(2026, 1, 26)):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token',
                    'action': 'subscription_confirm',
                    'user_id': '10',
                    'period_days': '30',
                    'payment_reference': 'PAY-2026-001',
                })

        self.assertEqual(response.status_code, 302)
        insert_call = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO subscription_renewals' in call.args[0]
        )
        self.assertEqual(insert_call.args[1][2], date(2026, 1, 26))
        self.assertEqual(insert_call.args[1][6], date(2026, 3, 2))
        self.assertEqual(insert_call.args[1][7], 3)
        self.assertTrue(connection.start_transaction.called)
        self.assertTrue(connection.commit.called)

    def test_confirmed_payment_sends_notification_after_renewal_commit(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.config['MAIL_DEFAULT_SENDER'] = 'billing@example.com'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = (
            [{'Field': 'present'}] * 6
            + [{
                'due_on': date(2026, 1, 31), 'amount': 100000,
                'reminder_email': 'owner@example.com',
                'nama_lengkap': 'Pemilik Toko', 'store_name': 'Toko Contoh',
            }, None]
        )
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.jakarta_today', return_value=date(2026, 1, 26)), \
                patch(
                    'app.routes.queue_subscription_notification',
                    return_value='failed',
                ) as queue_email:
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token',
                    'action': 'subscription_confirm',
                    'user_id': '10',
                    'period_days': '30',
                    'payment_reference': 'PAY-2026-002',
                })

        self.assertEqual(response.status_code, 302)
        queue_email.assert_called_once()
        self.assertEqual(queue_email.call_args.args[2], 'payment_confirmed')
        email = queue_email.call_args.args[4]
        self.assertEqual(email['To'], 'owner@example.com')
        body = email.get_body(preferencelist=('plain',)).get_content()
        self.assertIn('Berhasil dikonfirmasi', body)
        self.assertIn('31 Januari 2026', body)
        self.assertIn('2 Maret 2026', body)
        self.assertIn('PAY-2026-002', body)
        self.assertTrue(connection.commit.called)
        connection.rollback.assert_not_called()

    def test_super_admin_can_save_customer_subscription_details(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.config['MAIL_DEFAULT_SENDER'] = 'billing@example.com'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = (
            [{'Field': 'present'}] * 6
            + [{'id': 10, 'nama_lengkap': 'Pemilik Toko'}, None]
        )
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.queue_subscription_notification', return_value='failed') as queue_email:
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token',
                    'action': 'subscription_update',
                    'user_id': '10',
                    'notification_key': 'a' * 32,
                    'reminder_email': 'owner@example.com',
                    'store_name': 'Toko Baru',
                    'started_on': '2026-01-01',
                    'due_on': '2026-01-31',
                    'amount': '125000',
                    'period_days': '30',
                    'whatsapp_phone': '081234567890',
                })

        self.assertEqual(response.status_code, 302)
        subscription_call = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO subscriptions' in call.args[0]
        )
        self.assertEqual(subscription_call.args[1][0], 10)
        self.assertEqual(subscription_call.args[1][1], '6281234567890')
        self.assertEqual(subscription_call.args[1][2], 'owner@example.com')
        settings_call = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO settings (owner_id,nama_toko)' in call.args[0]
        )
        self.assertEqual(settings_call.args[1], (10, 'Toko Baru'))
        queue_email.assert_called_once()
        self.assertEqual(queue_email.call_args.args[2], 'subscription_saved')
        connection.commit.assert_called_once()
        connection.rollback.assert_not_called()

    def test_subscription_email_validation_rejects_invalid_address_before_saving(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = [{'Field': 'present'}] * 6
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.queue_subscription_notification') as queue_email:
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token',
                    'action': 'subscription_update',
                    'user_id': '10',
                    'notification_key': 'a' * 32,
                    'reminder_email': 'bukan-email',
                    'store_name': 'Toko',
                    'started_on': '2026-01-01',
                    'due_on': '2026-01-31',
                    'amount': '125000',
                    'period_days': '30',
                })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(any(
            'INSERT INTO subscriptions' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        queue_email.assert_not_called()
        connection.commit.assert_not_called()

    def test_subscription_account_toggle_preserves_subscription_dates(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = (
            [{'Field': 'present'}] * 6
            + [
                {'role': 'admin'},
                {'started_on': date(2026, 1, 1), 'due_on': date(2026, 1, 31)},
            ]
        )
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token', 'action': 'status',
                    'user_id': '10', 'is_active': '1',
                })

        self.assertEqual(response.status_code, 302)
        status_update = next(
            call for call in cursor.execute.call_args_list
            if 'SET is_active=1,active_from=%s,active_until=%s' in call.args[0]
        )
        self.assertEqual(status_update.args[1][0], datetime(2026, 1, 1))
        self.assertEqual(status_update.args[1][1].date(), date(2026, 1, 31))

    def test_super_admin_cannot_confirm_a_duplicate_payment_reference(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.side_effect = (
            [{'Field': 'present'}] * 6
            + [
                {'due_on': date(2026, 1, 31), 'amount': 100000},
                {'id': 5},
            ]
        )
        connection = Mock()
        connection.cursor.return_value = cursor
        with patch('app.routes.get_db_connection', return_value=connection):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 3, 'role': 'web_admin',
                        '_csrf_token': 'test-token',
                    })
                response = client.post('/system-users', data={
                    'csrf_token': 'test-token',
                    'action': 'subscription_confirm',
                    'user_id': '10',
                    'period_days': '30',
                    'payment_reference': 'PAY-2026-001',
                })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(any(
            'INSERT INTO subscription_renewals' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()


if __name__ == '__main__':
    unittest.main()
