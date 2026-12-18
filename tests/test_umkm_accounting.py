import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from flask import Flask, session

from app.accounting import account_totals, validate_journal_lines
from app.routes import _statement_balance, main_bp
from app.security import hash_password


class UmkmAccountingTest(unittest.TestCase):
    def test_new_umkm_login_opens_separate_profile_for_credentials_change(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 7,
            'username': 'pembukuan_toko',
            'password': hash_password('password-awal-umkm'),
            'nama_lengkap': 'Pemilik Toko',
            'role': 'umkm',
            'is_active': 1,
            'umkm_access_managed': 0,
            'must_change_credentials': 1,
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
                    'username': 'pembukuan_toko',
                    'password': 'password-awal-umkm',
                })
                with client.session_transaction() as browser_session:
                    self.assertTrue(browser_session['credentials_change_required'])
                    self.assertEqual(browser_session['role'], 'umkm')

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/umkm/akun-saya'))

    def test_journal_lines_must_balance(self):
        lines = validate_journal_lines([
            {'account_id': 1, 'debit': '125000', 'credit': '0'},
            {'account_id': 2, 'debit': '0', 'credit': '125000'},
        ])
        self.assertEqual(lines[0]['debit'], Decimal('125000.00'))
        self.assertEqual(lines[1]['credit'], Decimal('125000.00'))

    def test_journal_lines_reject_unbalanced_amounts(self):
        with self.assertRaisesRegex(ValueError, 'harus sama'):
            validate_journal_lines([
                {'account_id': 1, 'debit': '100', 'credit': '0'},
                {'account_id': 2, 'debit': '0', 'credit': '90'},
            ])

    def test_journal_lines_explain_how_to_fix_both_sides_in_one_row(self):
        with self.assertRaisesRegex(ValueError, 'Kosongkan salah satunya'):
            validate_journal_lines([
                {'account_id': 1, 'debit': '100', 'credit': '100'},
            ])

    def test_journal_lines_require_two_nonzero_rows(self):
        with self.assertRaisesRegex(ValueError, 'minimal dua baris'):
            validate_journal_lines([
                {'account_id': 1, 'debit': '100', 'credit': '0'},
            ])

    def test_journal_lines_reject_non_finite_numbers(self):
        with self.assertRaisesRegex(ValueError, 'angka yang valid'):
            validate_journal_lines([
                {'account_id': 1, 'debit': 'NaN', 'credit': '0'},
                {'account_id': 2, 'debit': '0', 'credit': 'NaN'},
            ])

    def test_account_totals_use_normal_balance(self):
        totals = account_totals([
            {
                'account_id': 1, 'account_code': '11001', 'account_name': 'Kas',
                'account_type': 'aset', 'normal_balance': 'debit',
                'debit': Decimal('150'), 'credit': Decimal('40'),
            },
            {
                'account_id': 2, 'account_code': '41001', 'account_name': 'Penjualan',
                'account_type': 'pendapatan', 'normal_balance': 'kredit',
                'debit': Decimal('20'), 'credit': Decimal('200'),
            },
        ])
        self.assertEqual([item['balance'] for item in totals], [Decimal('110'), Decimal('180')])

    def test_financial_statement_signs_contra_accounts_correctly(self):
        contra_asset = {
            'account_type': 'aset', 'debit': Decimal('0'), 'credit': Decimal('25')
        }
        sales_return = {
            'account_type': 'pendapatan', 'debit': Decimal('25'), 'credit': Decimal('0')
        }
        owner_withdrawal = {
            'account_type': 'ekuitas', 'debit': Decimal('25'), 'credit': Decimal('0')
        }
        self.assertEqual(_statement_balance(contra_asset), Decimal('-25'))
        self.assertEqual(_statement_balance(sales_return), Decimal('-25'))
        self.assertEqual(_statement_balance(owner_withdrawal), Decimal('-25'))

    def test_umkm_role_cannot_open_cashier_routes(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['user_id'] = 7
                browser_session['role'] = 'umkm'
            response = client.get('/transaksi')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/umkm/'))

    def test_non_umkm_role_cannot_open_accounting_layer(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['user_id'] = 7
                browser_session['role'] = 'kasir'
            response = client.get('/umkm/akun')
        self.assertEqual(response.status_code, 302)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_db_connection')
    def test_umkm_profile_uses_pos_shell_without_cashier_menu(
        self, get_db_connection, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'username': 'umkm',
            'nama_lengkap': 'Pembukuan UMKM',
            'role': 'umkm',
            'created_at': None,
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['user_id'] = 7
                browser_session['role'] = 'umkm'
                browser_session['nama_lengkap'] = 'Pembukuan UMKM'
            response = client.get('/umkm/akun-saya')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Akun Saya', response.data)
        self.assertIn(b'name="new_password"', response.data)
        self.assertIn(b'data-password-toggle="new-password"', response.data)
        self.assertIn(b'name="profile_photo"', response.data)
        self.assertIn(b'name="nama_usaha"', response.data)
        self.assertIn(b'Nama Lengkap', response.data)
        self.assertIn(b'data-bs-target="#editUmkmProfileModal"', response.data)
        self.assertIn(b'id="editUmkmProfileModal"', response.data)
        self.assertIn(b'modal-dialog-scrollable', response.data)
        self.assertIn(b'class="col-12 col-md-6"', response.data)
        self.assertIn(b'>Edit Profil', response.data)
        self.assertIn(b'Logout', response.data)
        self.assertNotIn(b'Transaksi Baru', response.data)
        self.assertNotIn(b'/transaksi', response.data)
        connection.close.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_journal_lines', return_value=[])
    @patch('app.routes.get_accounts')
    def test_invalid_journal_keeps_form_values_and_explains_the_row(
        self, get_accounts, _get_journal_lines, _umkm_access_is_valid
    ):
        get_accounts.return_value = [{
            'id': 1,
            'account_code': '11001',
            'account_name': 'Kas',
            'account_type': 'aset',
            'normal_balance': 'debit',
        }]
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['user_id'] = 7
                browser_session['role'] = 'umkm'
            response = client.post('/umkm/jurnal', data={
                'journal_date': '2026-11-10',
                'reference': 'TEST-1',
                'description': 'Uji validasi jurnal',
                'journal_type': 'umum',
                'cash_flow_category': 'operasional',
                'account_id': ['1', '', ''],
                'debit': ['100000', '', ''],
                'credit': ['100000', '', ''],
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Kosongkan salah satunya', response.data)
        self.assertIn(b'value="100000"', response.data)
        self.assertIn(b'Uji validasi jurnal', response.data)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_accounts')
    @patch('app.routes.get_db_connection')
    @patch('app.routes.post_opening_balance_journal', return_value=(90, True))
    def test_opening_balance_route_posts_once_through_accounting_helper(
        self, post_opening_balance, get_db_connection, get_accounts,
        _umkm_access_is_valid
    ):
        get_accounts.return_value = [
            {'id': 1, 'account_code': '11001', 'account_name': 'Kas',
             'account_type': 'aset', 'normal_balance': 'debit'},
            {'id': 2, 'account_code': '31001', 'account_name': 'Modal Sendiri',
             'account_type': 'ekuitas', 'normal_balance': 'kredit'},
        ]
        cursor = Mock()
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 7, 'role': 'umkm', '_csrf_token': 'token-sah',
                })
            response = client.post('/umkm/neraca-awal', data={
                'csrf_token': 'token-sah',
                'journal_date': '2026-12-01',
                'description': 'Saldo awal usaha bulan Desember',
                'account_id': ['1', '2'],
                'debit': ['500000', '0'],
                'credit': ['0', '500000'],
            })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.location.endswith('/umkm/neraca-awal'),
            response.location,
        )
        post_opening_balance.assert_called_once()
        self.assertEqual(post_opening_balance.call_args.args[1:3], (7, '2026-12-01'))
        self.assertEqual(
            post_opening_balance.call_args.args[3],
            [
                {'account_id': '1', 'debit': '500000', 'credit': '0'},
                {'account_id': '2', 'debit': '0', 'credit': '500000'},
            ],
        )
        self.assertEqual(
            post_opening_balance.call_args.args[4],
            'Saldo awal usaha bulan Desember',
        )
        connection.commit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
