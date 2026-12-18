import io
import json
import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import Mock, patch
from werkzeug.security import check_password_hash

from flask import Flask

from app.routes import main_bp


class AdminWebTest(unittest.TestCase):
    @patch('app.routes.get_subscription_for_owner', return_value=None)
    @patch('app.routes.get_account_owner_id', return_value=1)
    @patch('app.routes.get_db_connection')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_backup_restore_reactivates_archived_products(
        self, _admin_access, get_db_connection, _get_account_owner_id,
        _get_subscription
    ):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [('barang',)],
            [(1,)],
            [('id',), ('user_id',), ('nama_barang',), ('is_active',)],
        ]
        cursor.fetchone.return_value = ('toko',)

        def execute(statement, _params=None):
            cursor.rowcount = 1 if statement.startswith('UPDATE barang SET is_active') else 0

        cursor.execute.side_effect = execute
        connection = Mock()
        connection.cursor.return_value = cursor
        connection.attach_mock(cursor, 'restore_cursor')
        get_db_connection.return_value = connection

        archive = {
            'format': 'sicatatin-store-backup-v1',
            'owner_id': 1,
            'store_username': 'toko',
            'tables': {
                'barang': [{
                    'id': 66,
                    'user_id': 1,
                    'nama_barang': 'EKO MIE ISI 2 PCS',
                }]
            },
        }
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'admin'})
            response = client.post('/admin/backup', data={
                'confirm_restore': 'PULIHKAN',
                'backup_file': (
                    io.BytesIO(json.dumps(archive).encode('utf-8')),
                    'backup.json',
                ),
            }, content_type='multipart/form-data')
            with client.session_transaction() as browser_session:
                flashes = browser_session.get('_flashes', [])

        self.assertEqual(response.status_code, 302)
        cursor.execute.assert_any_call(
            """UPDATE barang SET is_active = 1
                           WHERE id = %s AND user_id = %s AND is_active = 0""",
            (66, 1)
        )
        self.assertIn(
            ('success', 'Pemulihan selesai. 1 baris data toko ditambahkan atau diaktifkan kembali; data yang sudah ada tidak ditimpa.'),
            flashes
        )
        self.assertLess(
            connection.method_calls.index(unittest.mock.call.start_transaction()),
            connection.method_calls.index(unittest.mock.call.restore_cursor.execute('SHOW TABLES'))
        )
        connection.commit.assert_called_once()

    @patch('app.routes.get_db_connection')
    def test_web_admin_permanently_deletes_owner_and_transaction_history(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'Field': 'is_active'},
            {'Field': 'active_from'},
            {'Field': 'active_until'},
            {'Field': 'duration_days'},
            {'Field': 'umkm_access_managed'},
            {'Field': 'deleted_at'},
            {
                'id': 23,
                'username': 'toko_23',
                'role': 'admin',
                'owner_id': 8,
                'nama_lengkap': 'Toko 23',
            },
            {'total': 0},
            None,
        ]
        cursor.fetchall.side_effect = [[], []]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 1,
                    'role': 'web_admin',
                    '_csrf_token': 'valid-token',
                })
            response = client.post('/system-users', data={
                'csrf_token': 'valid-token',
                'action': 'delete',
                'user_id': '23',
            })

        self.assertEqual(response.status_code, 302)
        executed_calls = cursor.execute.call_args_list
        executed_sql = [call.args[0] for call in executed_calls]
        detail_delete_index = next(
            index for index, sql in enumerate(executed_sql)
            if 'DELETE dt FROM detail_transaksi dt' in sql
        )
        transaction_delete_index = next(
            index for index, sql in enumerate(executed_sql)
            if 'DELETE t FROM transaksi t' in sql
        )
        account_delete_index = next(
            index for index, sql in enumerate(executed_sql)
            if "DELETE FROM users WHERE id=%s AND role IN ('admin','kasir','umkm')" in sql
        )
        self.assertEqual(executed_calls[detail_delete_index].args[1], (23, 8))
        self.assertEqual(executed_calls[transaction_delete_index].args[1], (23, 8))
        self.assertLess(detail_delete_index, transaction_delete_index)
        self.assertLess(transaction_delete_index, account_delete_index)
        self.assertTrue(any(
            'UPDATE barcode_produk SET user_id = NULL' in sql
            for sql in executed_sql
        ))
        self.assertFalse(any('deleted_at=NOW()' in sql for sql in executed_sql))
        connection.commit.assert_called_once()

    @patch('app.routes.seed_chart_accounts')
    @patch('app.routes.get_db_connection')
    def test_web_admin_creates_umkm_account_and_seeds_chart(
        self, get_db_connection, seed_accounts
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [None, None, None, None, None]
        admin_row = {
            'id': 8,
            'username': 'admin_umum',
            'password': 'admin-secret',
            'nama_lengkap': 'Admin Umum',
            'role': 'admin',
            'active_from': None,
            'active_until': None,
            'duration_days': None,
            'is_active': 1,
        }
        cursor.fetchall.side_effect = [
            [admin_row],
            [admin_row],
            [{
                'id': 23,
                'username': 'toko_umkm',
                'password': 'secret',
                'nama_lengkap': 'Toko UMKM',
                'nama_usaha': 'Toko Dagang',
                'umkm_access_managed': 1,
                'is_active': 0,
                'active_from': None,
                'active_until': None,
                'duration_days': None,
                'created_at': None,
            }],
        ]
        cursor.lastrowid = 23
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['user_id'] = 1
                browser_session['role'] = 'web_admin'
                browser_session['_csrf_token'] = 'valid-token'
            response = client.post('/admin-web', data={
                'csrf_token': 'valid-token',
                'create_umkm': '1',
                'umkm_username': 'toko_umkm',
                'umkm_password': 'secret-password-1',
                'umkm_nama_lengkap': 'Toko UMKM',
                'umkm_nama_usaha': 'Toko Dagang',
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'Akun UMKM berhasil dibuat dan nonaktif sampai masa akses diaktifkan.',
            response.data
        )
        self.assertIn(b'toko_umkm', response.data)
        self.assertNotIn(b'data-copy-password=', response.data)
        self.assertNotIn(b'value="secret-password-1"', response.data)
        self.assertNotIn(b'value="admin-secret"', response.data)
        self.assertNotIn(b'Alamat login:', response.data)
        self.assertNotIn(b'data-login-url=', response.data)
        insert_call = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO users' in call.args[0]
        )
        self.assertEqual(insert_call.args[1][0], 'toko_umkm')
        self.assertIn('must_change_credentials', insert_call.args[0])
        self.assertTrue(check_password_hash(insert_call.args[1][1], 'secret-password-1'))
        self.assertEqual(insert_call.args[1][2], 'Toko UMKM')
        cursor.execute.assert_any_call(
            'UPDATE users SET owner_id = %s WHERE id = %s', (23, 23)
        )
        cursor.execute.assert_any_call(
            'INSERT INTO settings (owner_id, nama_toko) VALUES (%s, %s)',
            (23, 'Toko Dagang')
        )
        seed_accounts.assert_called_once_with(23, cursor)
        connection.commit.assert_called()

    @patch('app.routes.get_db_connection')
    def test_super_admin_creates_paid_active_customer_for_30_days(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [None] * 6
        cursor.lastrowid = 23
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with patch('app.routes.jakarta_today', return_value=date(2026, 12, 14)), \
                patch('app.routes.secrets.token_hex', return_value='abcde12345'), \
                patch('app.routes.secrets.token_urlsafe', return_value='generated-password-123'):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 1,
                        'role': 'web_admin',
                        '_csrf_token': 'valid-token',
                    })
                response = client.post(
                    '/system-users',
                    data={
                        'csrf_token': 'valid-token',
                        'action': 'create_customer',
                        'store_name': 'Toko Baru',
                        'email': 'customer@example.com',
                        'phone': '08123456789',
                    },
                    headers={'X-Requested-With': 'XMLHttpRequest'},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['success'])
        self.assertTrue(response.json['account']['active'])
        self.assertEqual(response.json['account']['role'], 'admin')
        insert_user = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO users' in call.args[0]
        )
        self.assertEqual(insert_user.args[1][0], 'customer_abcde12345')
        self.assertTrue(check_password_hash(
            insert_user.args[1][1], 'generated-password-123'
        ))
        self.assertEqual(insert_user.args[1][2:],
                         ('Toko Baru', datetime(2026, 12, 14), datetime(2027, 1, 13, 23, 59, 59, 999999)))
        cursor.execute.assert_any_call(
            """INSERT INTO settings (owner_id,nama_toko,telepon,email)
                           VALUES (%s,%s,%s,%s)
                           ON DUPLICATE KEY UPDATE
                               nama_toko=VALUES(nama_toko),
                               telepon=VALUES(telepon),
                               email=VALUES(email)""",
            (23, 'Toko Baru', '08123456789', 'customer@example.com')
        )
        insert_subscription = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO subscriptions' in call.args[0]
        )
        self.assertIn("'paid',30", insert_subscription.args[0])
        self.assertEqual(
            insert_subscription.args[1],
            (
                23, '628123456789', 'customer@example.com',
                date(2026, 12, 14), date(2027, 1, 13), Decimal('35000.00'),
            )
        )
        connection.commit.assert_called_once()

    @patch('app.routes.get_db_connection')
    def test_super_admin_customer_creation_rejects_invalid_email(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [None] * 6
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 1,
                    'role': 'web_admin',
                    '_csrf_token': 'valid-token',
                })
            response = client.post(
                '/system-users',
                data={
                    'csrf_token': 'valid-token',
                    'action': 'create_customer',
                    'store_name': 'Toko Baru',
                    'email': 'not-an-email',
                    'phone': '08123456789',
                },
                headers={'X-Requested-With': 'XMLHttpRequest'},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn('Email penerima pengingat', response.json['message'])
        self.assertFalse(any(
            'INSERT INTO users' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()


if __name__ == '__main__':
    unittest.main()
