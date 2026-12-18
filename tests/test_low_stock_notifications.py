import unittest
from unittest.mock import Mock, patch

from flask import Flask

from app.notifications import crossed_low_stock_threshold, send_low_stock_email
from app.routes import main_bp


class LowStockNotificationsTest(unittest.TestCase):
    def test_notification_only_triggers_when_stock_crosses_threshold(self):
        self.assertTrue(crossed_low_stock_threshold(6, 5, 5))
        self.assertFalse(crossed_low_stock_threshold(5, 4, 5))
        self.assertFalse(crossed_low_stock_threshold(6, 6, 5))

    def test_disabled_notifications_do_not_require_smtp_configuration(self):
        app = Flask(__name__)
        with app.app_context():
            sent = send_low_stock_email(
                {'email_notification': 0},
                [{'nama_barang': 'Kopi', 'stok': 2}],
            )
        self.assertFalse(sent)

    @patch('app.notifications.smtplib.SMTP')
    def test_enabled_notification_sends_a_stock_alert_email(self, smtp_factory):
        smtp = smtp_factory.return_value.__enter__.return_value
        app = Flask(__name__)
        app.config.update({
            'MAIL_SERVER': 'smtp.example.com',
            'MAIL_PORT': 587,
            'MAIL_USE_TLS': True,
            'MAIL_USE_SSL': False,
            'MAIL_USERNAME': 'sender@example.com',
            'MAIL_PASSWORD': 'test-password',
            'MAIL_DEFAULT_SENDER': 'sender@example.com',
            'MAIL_TIMEOUT': 5,
        })

        with app.app_context():
            sent = send_low_stock_email({
                'email_notification': 1,
                'notification_email': 'owner@example.com',
                'nama_toko': 'Toko Kopi',
                'low_stock_threshold': 5,
            }, [{'nama_barang': 'Kopi Arabika', 'stok': 4}])

        self.assertTrue(sent)
        smtp.login.assert_called_once_with('sender@example.com', 'test-password')
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(message['To'], 'owner@example.com')
        self.assertIn('Kopi Arabika: 4 unit', message.get_content())

    def test_enabled_notification_reports_missing_smtp_configuration(self):
        app = Flask(__name__)
        with app.app_context(), self.assertRaisesRegex(RuntimeError, 'belum dikonfigurasi'):
            send_low_stock_email({
                'email_notification': 1,
                'notification_email': 'owner@example.com',
            }, [{'nama_barang': 'Kopi', 'stok': 4}])

    @patch('app.routes.send_low_stock_email')
    @patch('app.routes.get_db_connection')
    @patch('app.routes.get_store_settings', return_value={
        'low_stock_threshold': 5,
        'email_notification': 1,
        'notification_email': 'owner@example.com',
    })
    @patch('app.routes.save_transaksi', return_value=True)
    @patch('app.routes.get_open_cash_shift', return_value=None)
    @patch('app.routes._permissions_for_request', return_value=[])
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=12)
    def test_checkout_sends_email_when_sale_crosses_low_stock_threshold(
        self, _owner_id, _admin_access, _permissions, _open_shift,
        _save_transaction, _store_settings, get_db_connection, send_email
    ):
        cursor = Mock()
        cursor.fetchall.return_value = [{
            'id': 8, 'nama_barang': 'Kopi Arabika', 'stok': 4,
        }]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 7,
                    'role': 'admin',
                    'cart': [{
                        'id': 8, 'harga_jual': 100, 'jumlah': 2, 'subtotal': 200,
                    }],
                })
            response = client.post('/checkout', data={
                'metode_pembayaran': 'tunai',
                'jumlah_bayar': '200',
            })

        self.assertEqual(response.status_code, 302)
        transaction_code = _save_transaction.call_args.args[0]
        self.assertRegex(
            transaction_code,
            r'^TRX-\d{14}$',
        )
        self.assertTrue(response.location.endswith(f'/cetak-struk/{transaction_code}'))
        send_email.assert_called_once_with(
            _store_settings.return_value,
            [{'nama_barang': 'Kopi Arabika', 'stok': 4}],
        )
        connection.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
