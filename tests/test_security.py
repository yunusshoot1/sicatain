import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from datetime import datetime

from flask import Flask, render_template, session
from app.routes import main_bp
from app.security import hash_password, verify_password
from werkzeug.security import check_password_hash


class SecurityTest(unittest.TestCase):
    def test_checkout_confirmation_focuses_the_confirm_button_for_enter(self):
        template_path = Path(__file__).resolve().parents[1] / 'templates' / 'transaksi.html'
        template = template_path.read_text(encoding='utf-8')

        self.assertIn(
            "checkoutModalElement.addEventListener('shown.bs.modal', "
            '() => confirmCheckoutButton.focus())',
            template,
        )

    @patch(
        'app.routes._load_user_permissions',
        return_value={'menu.transaksi': True, 'menu.riwayat_transaksi': True},
    )
    def test_dashboard_shows_recent_transaction_details_and_receipt_link(
        self, load_user_permissions
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        app.jinja_env.filters['id_number'] = lambda value: f'{value:,.0f}'

        with app.test_request_context('/dashboard'):
            session.update({
                'user_id': 12,
                'role': 'kasir',
                'nama_lengkap': 'Kasir Toko',
            })
            response = render_template('dashboard.html', data={
                'transaksi_hari_ini': 1,
                'pendapatan_harian': 15000,
                'items_hari_ini': 2,
                'low_stock': 0,
                'transaksi_terakhir': [{
                    'kode_transaksi': 'AB12CD34EF',
                    'nama_pelanggan': 'Pelanggan Baru',
                    'nama_kasir': 'Kasir Toko',
                    'metode_pembayaran': 'Tunai',
                    'created_at': datetime(2026, 4, 4, 10, 30),
                    'total': 15000,
                }],
            })

        self.assertIn('Transaksi Terakhir', response)
        self.assertIn('Pelanggan Baru', response)
        self.assertIn('Kasir Toko', response)
        self.assertIn('04/04/2026 10:30', response)
        self.assertIn('AB12CD34EF', response)
        self.assertIn('Detail', response)
        self.assertIn('/cetak-struk/AB12CD34EF', response)
        load_user_permissions.assert_called_once_with('kasir', 12)

    def test_create_account_form_posts_to_system_users_route(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with app.test_request_context('/admin-web/system-users/'):
            response = render_template(
                'system_users.html',
                users=[],
                admins=[],
                filters={'search': '', 'role': '', 'status': '', 'sort': 'newest'},
                page=1,
                pages=1,
                total=0,
                csrf_token='test-token',
            )

        self.assertIn(
            '<form method="post" id="createAccountForm" action="/system-users"',
            response,
        )
        self.assertIn(
            '<form method="post" id="createCustomerForm" action="/system-users"',
            response,
        )
        self.assertIn("const endpoint = accountForm.getAttribute('action')", response)
        self.assertIn('fetch(endpoint, {', response)
        self.assertIn('data-password-strength', response)
        self.assertIn('password-strength.css', response)
        self.assertIn('password-strength.js', response)
        self.assertNotIn('form.action', response)

    def test_first_login_profile_has_password_visibility_toggles(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with app.test_request_context('/profile'):
            response = render_template(
                'profile.html',
                user={
                    'username': 'temporary_user',
                    'nama_lengkap': 'Pengguna Baru',
                    'role': 'kasir',
                    'profile_photo': None,
                },
                credentials_change_required=True,
                csrf_token='test-token',
            )

        self.assertIn('data-password-toggle="requiredCurrentPassword"', response)
        self.assertIn('data-password-toggle="requiredNewPassword"', response)
        self.assertIn('data-password-toggle="requiredConfirmPassword"', response)
        self.assertIn('id="requiredNewPassword"', response)
        self.assertIn('id="requiredConfirmPassword"', response)
        self.assertEqual(response.count('data-password-strength'), 2)

    def test_legacy_plaintext_password_is_accepted_for_upgrade(self):
        self.assertEqual(verify_password('legacy-password', 'legacy-password'), (True, True))
        self.assertEqual(verify_password('legacy-password', 'incorrect'), (False, False))

    def test_new_password_is_hashed_and_verified(self):
        stored = hash_password('strong-password-123')
        self.assertNotEqual(stored, 'strong-password-123')
        self.assertTrue(stored.startswith('scrypt:'))
        self.assertEqual(verify_password(stored, 'strong-password-123'), (True, False))
        self.assertEqual(verify_password(stored, 'incorrect'), (False, False))

    def test_sensitive_admin_post_requires_csrf_token(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'web_admin'})
            response = client.post('/system-users', data={'action': 'create'})
        self.assertEqual(response.status_code, 400)

    def test_cash_shift_post_requires_csrf_token(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'kasir'})
            response = client.post('/kas-shift', data={'action': 'open'})
        self.assertEqual(response.status_code, 400)

    def test_supplier_return_post_requires_csrf_token(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'web_admin'})
            response = client.post('/retur-supplier', data={
                'supplier_id': '1',
                'barang_id': '1',
                'jumlah': '1',
            })
        self.assertEqual(response.status_code, 400)

    def test_stock_mutation_post_requires_csrf_token(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'admin'})
            response = client.post('/mutasi-stok', data={
                'barang_id': '1',
                'direction': 'out',
                'quantity': '1',
                'reason': 'Rusak',
            })
        self.assertEqual(response.status_code, 400)

    def test_umkm_profile_post_requires_csrf_token(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/akun-saya', data={'remove_profile_photo': '1'})
        self.assertEqual(response.status_code, 400)

    def test_new_account_is_redirected_to_profile_until_credentials_change(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 8,
                    'role': 'admin',
                    'credentials_change_required': True,
                })
            response = client.get('/dashboard')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/profile')

    def test_login_sends_new_account_to_required_credentials_form(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 8,
            'username': 'temporary_cashier',
            'password': hash_password('temporary-password-123'),
            'nama_lengkap': 'Kasir Baru',
            'role': 'kasir',
            'is_active': 1,
            'must_change_credentials': 1,
        }
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.routes.get_db_connection', return_value=connection):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session['_csrf_token'] = 'test-csrf-token'
                response = client.post('/login', data={
                    'csrf_token': 'test-csrf-token',
                    'username': 'temporary_cashier',
                    'password': 'temporary-password-123',
                })
                with client.session_transaction() as browser_session:
                    self.assertTrue(browser_session['credentials_change_required'])

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/profile')

    def test_normal_login_starts_at_dashboard_and_marks_sidebar_for_reset(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 8,
            'username': 'admin_toko',
            'password': hash_password('password-aman-123'),
            'nama_lengkap': 'Admin Toko',
            'role': 'admin',
            'is_active': 1,
            'must_change_credentials': 0,
            'profile_photo': None,
        }
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.routes.get_db_connection', return_value=connection), \
             patch('app.routes._login_throttled', return_value=False):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session['_csrf_token'] = 'test-csrf-token'
                response = client.post('/login', data={
                    'csrf_token': 'test-csrf-token',
                    'username': 'admin_toko',
                    'password': 'password-aman-123',
                })
                with client.session_transaction() as browser_session:
                    self.assertTrue(browser_session['navigation_reset'])

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/dashboard')

    def test_required_credential_change_updates_username_and_password(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        cursor = Mock()
        cursor.fetchone.return_value = {
            'password': hash_password('temporary-password-123')
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        account = {
            'id': 8,
            'username': 'temporary_admin',
            'nama_lengkap': 'Admin Baru',
            'role': 'admin',
            'must_change_credentials': 1,
        }

        with patch('app.routes.get_db_connection', return_value=connection), \
                patch('app.routes.get_user_by_id', return_value=account), \
                patch('app.routes._admin_access_is_valid', return_value=True):
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 8,
                        'role': 'admin',
                        'credentials_change_required': True,
                        'password_change_required': True,
                        '_csrf_token': 'test-csrf-token',
                    })
                response = client.post('/profile', data={
                    'csrf_token': 'test-csrf-token',
                    'change_credentials': '1',
                    'current_password': 'temporary-password-123',
                    'new_username': 'admin_baru',
                    'new_password': 'my-new-password-456',
                    'confirm_password': 'my-new-password-456',
                })
                with client.session_transaction() as browser_session:
                    self.assertEqual(browser_session['username'], 'admin_baru')
                    self.assertNotIn('credentials_change_required', browser_session)
                    self.assertNotIn('password_change_required', browser_session)

        self.assertEqual(response.status_code, 302)
        update_call = next(
            call for call in cursor.execute.call_args_list
            if 'must_change_credentials=0' in call.args[0]
        )
        self.assertEqual(update_call.args[1][0], 'admin_baru')
        self.assertTrue(
            check_password_hash(update_call.args[1][1], 'my-new-password-456')
        )
        self.assertEqual(update_call.args[1][2], 8)
        connection.commit.assert_called_once()

    @patch('app.routes.get_db_connection')
    @patch('app.routes.get_user_by_id')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_required_credential_change_rejects_password_under_ten_characters(
        self, _admin_access, get_user_by_id, get_db_connection
    ):
        get_user_by_id.return_value = {
            'id': 8,
            'username': 'temporary_admin',
            'nama_lengkap': 'Admin Baru',
            'role': 'admin',
            'must_change_credentials': 1,
        }
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 8,
                    'role': 'admin',
                    'credentials_change_required': True,
                    'password_change_required': True,
                    '_csrf_token': 'test-csrf-token',
                })
            response = client.post('/profile', data={
                'csrf_token': 'test-csrf-token',
                'change_credentials': '1',
                'current_password': 'temporary-password-123',
                'new_username': 'admin_baru',
                'new_password': 'short123',
                'confirm_password': 'short123',
            })
            with client.session_transaction() as browser_session:
                flashes = browser_session.get('_flashes', [])

        self.assertEqual(response.status_code, 302)
        self.assertTrue(any(
            category == 'danger' and 'minimal 10 karakter' in message
            for category, message in flashes
        ))
        get_db_connection.assert_not_called()

    @patch('app.routes.seed_chart_accounts')
    @patch('app.routes.get_db_connection')
    def test_umkm_account_creation_returns_one_time_generated_credentials(
        self, get_db_connection, seed_accounts
    ):
        cursor = Mock()
        cursor.fetchone.return_value = None
        cursor.lastrowid = 44
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 1,
                    'role': 'web_admin',
                    '_csrf_token': 'test-csrf-token',
                })
            response = client.post(
                '/system-users',
                data={
                    'action': 'create', 'role': 'umkm',
                    'nama_lengkap': 'Pengguna Baru', 'nama_usaha': 'Usaha Baru',
                    'activate': '1',
                    'csrf_token': 'test-csrf-token',
                },
                headers={'X-Requested-With': 'XMLHttpRequest'},
            )

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertTrue(result['success'])
        account = result['account']
        self.assertTrue(account['username'].startswith('umkm_'))
        self.assertGreaterEqual(len(account['password']), 10)
        self.assertEqual(account['nama_usaha'], 'Usaha Baru')
        self.assertTrue(account['active'])
        insert_call = next(call for call in cursor.execute.call_args_list if 'INSERT INTO users' in call.args[0])
        self.assertIn('must_change_credentials', insert_call.args[0])
        self.assertTrue(check_password_hash(insert_call.args[1][1], account['password']))
        seed_accounts.assert_called_once_with(44, cursor)


if __name__ == '__main__':
    unittest.main()
