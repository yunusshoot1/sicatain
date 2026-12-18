import unittest
from unittest.mock import Mock, patch
from werkzeug.security import check_password_hash, generate_password_hash

from flask import Flask

from app.routes import _umkm_access_is_valid, main_bp


class UmkmAccountManagementTest(unittest.TestCase):
    @patch('app.routes._umkm_access_is_valid', return_value=False)
    @patch('app.routes._login_throttled', return_value=False)
    @patch('app.routes.get_db_connection')
    def test_expired_linked_umkm_account_cannot_log_in(
        self, get_db_connection, _login_throttled, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 42,
            'username': 'umkm_toko',
            'password': generate_password_hash('password-awal-umkm'),
            'nama_lengkap': 'Pemilik Toko',
            'role': 'umkm',
            'pos_owner_id': 15,
            'umkm_access_managed': 0,
            'is_active': 1,
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session['_csrf_token'] = 'test-csrf-token'
            response = client.post('/login', data={
                'csrf_token': 'test-csrf-token',
                'username': 'umkm_toko',
                'password': 'password-awal-umkm',
            })
            with client.session_transaction() as browser_session:
                self.assertNotIn('user_id', browser_session)

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Masa aktif akun UMKM sudah berakhir.', response.data)
        _umkm_access_is_valid.assert_called_once_with(42)

    @patch('app.routes.get_db_connection')
    def test_linked_umkm_access_tracks_pos_subscription_expiry_and_extension(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {
                'role': 'umkm',
                'umkm_access_managed': 0,
                'is_active': 1,
                'pos_owner_id': 15,
                'linked_admin_id': 15,
                'pos_is_active': 1,
                'pos_active_until': '2020-01-01 23:59:59',
                'pos_subscription_due_on': '2020-01-01',
            },
            {
                'role': 'umkm',
                'umkm_access_managed': 0,
                'is_active': 1,
                'pos_owner_id': 15,
                'linked_admin_id': 15,
                'pos_is_active': 1,
                'pos_active_until': '2999-01-01 23:59:59',
                'pos_subscription_due_on': '2999-01-01',
            },
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertFalse(_umkm_access_is_valid(42))
        self.assertTrue(_umkm_access_is_valid(42))
        self.assertEqual(cursor.execute.call_count, 2)
        self.assertIn('LEFT JOIN subscriptions', cursor.execute.call_args.args[0])

    @patch('app.routes.render_template', return_value='account page')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=15)
    @patch('app.routes.get_db_connection')
    def test_admin_can_reset_only_the_linked_umkm_account_password(
        self, get_db_connection, _get_account_owner_id, _admin_access,
        render_template
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 42,
            'username': 'umkm_toko',
            'nama_lengkap': 'Pemilik Toko',
            'pos_owner_id': 15,
            'nama_usaha': 'Toko Contoh',
        }
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 15,
                    'role': 'admin',
                    '_csrf_token': 'test-csrf-token',
                })
            response = client.post('/admin/pembukuan-umkm', data={
                'csrf_token': 'test-csrf-token',
                'action': 'reset_password',
            })

        self.assertEqual(response.status_code, 200)
        select_call = cursor.execute.call_args_list[0]
        self.assertIn("u.role='umkm' AND u.pos_owner_id=%s", select_call.args[0])
        self.assertEqual(select_call.args[1], (15,))
        update_call = cursor.execute.call_args_list[1]
        self.assertIn("WHERE id=%s AND role='umkm' AND pos_owner_id=%s", update_call.args[0])
        self.assertEqual(update_call.args[1][1:], (42, 15))
        self.assertTrue(check_password_hash(
            update_call.args[1][0],
            render_template.call_args.kwargs['account']['initial_password']
        ))
        self.assertIn('must_change_credentials=1', update_call.args[0])
        connection.commit.assert_called_once()

    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_admin_umkm_account_post_requires_csrf_token(self, _admin_access):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 15, 'role': 'admin'})
            response = client.post('/admin/pembukuan-umkm', data={
                'action': 'reset_password',
            })

        self.assertEqual(response.status_code, 400)

    @patch('app.routes._umkm_access_is_valid', return_value=False)
    def test_expired_umkm_access_is_logged_out(self, _umkm_access_is_valid):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/akun-saya')
            with client.session_transaction() as browser_session:
                self.assertNotIn('user_id', browser_session)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))

    @patch('app.routes._umkm_access_is_valid', return_value=None)
    def test_umkm_access_verification_failure_denies_session(
        self, _umkm_access_is_valid
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/akun-saya')
            with client.session_transaction() as browser_session:
                self.assertNotIn('user_id', browser_session)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_db_connection')
    def test_umkm_can_update_username_name_and_password(
        self, get_db_connection, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 7}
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
                    'role': 'umkm',
                    'username': 'old',
                    'nama_lengkap': 'Nama Lama',
                    '_csrf_token': 'test-csrf-token',
                })
            response = client.post('/umkm/akun-saya', data={
                'csrf_token': 'test-csrf-token',
                'username': 'new',
                'nama_lengkap': 'Nama Baru',
                'nama_usaha': 'Usaha Baru',
                'telepon': '08123456789',
                'email': 'baru@example.com',
                'alamat': 'Jalan Baru',
                'new_password': 'password-baru',
            })
            with client.session_transaction() as browser_session:
                self.assertEqual(browser_session['username'], 'new')
                self.assertEqual(browser_session['nama_lengkap'], 'Nama Baru')

        self.assertEqual(response.status_code, 302)
        update_call = next(
            call for call in cursor.execute.call_args_list
            if 'UPDATE users' in call.args[0]
        )
        self.assertIn("WHERE id = %s AND role = 'umkm'", update_call.args[0])
        self.assertEqual(update_call.args[1][0:2], ('new', 'Nama Baru'))
        self.assertTrue(check_password_hash(update_call.args[1][2], 'password-baru'))
        self.assertEqual(update_call.args[1][3:], (None, 7))
        self.assertTrue(any(
            'INSERT INTO settings' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        self.assertTrue(any(
            'SET must_change_credentials=0' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.commit.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_accounts', return_value=[{
        'id': 1, 'account_code': '11001', 'account_name': 'Kas',
        'account_type': 'aset', 'normal_balance': 'debit',
    }])
    @patch('app.routes.get_db_connection')
    def test_umkm_can_edit_own_journal(
        self, get_db_connection, _get_accounts, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 9}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/jurnal', data={
                'journal_id': '9',
                'journal_date': '2026-11-17',
                'reference': 'REF-9',
                'description': 'Jurnal diperbarui',
                'journal_type': 'umum',
                'cash_flow_category': 'operasional',
                'account_id': ['1', '1'],
                'debit': ['100', ''],
                'credit': ['', '100'],
            })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(any(
            'WHERE id = %s AND owner_id = %s' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        self.assertTrue(any(
            'UPDATE umkm_journals' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        cursor.executemany.assert_called_once()
        connection.commit.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_accounts', return_value=[])
    @patch('app.routes.get_db_connection')
    def test_umkm_can_delete_only_own_journal(
        self, get_db_connection, _get_accounts, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/jurnal', data={'delete_journal_id': '9'})
            with client.session_transaction() as browser_session:
                self.assertIn(
                    ('umkm_toast_success', 'Jurnal berhasil dihapus.'),
                    browser_session['_flashes']
                )

        self.assertEqual(response.status_code, 302)
        cursor.execute.assert_called_once_with(
            """DELETE FROM umkm_journals
                       WHERE id = %s AND owner_id = %s AND source_type = 'manual'""",
            ('9', 7)
        )
        connection.commit.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_journal_lines', return_value=[{
        'journal_id': 9,
        'journal_date': '2026-11-17',
        'reference': 'REF-9',
        'description': 'Jurnal lama',
        'journal_type': 'umum',
        'cash_flow_category': 'operasional',
        'account_id': 1,
        'account_code': '11001',
        'account_name': 'Kas',
        'account_type': 'aset',
        'normal_balance': 'debit',
        'debit': 100,
        'credit': 0,
    }, {
        'journal_id': 9,
        'journal_date': '2026-11-17',
        'reference': 'REF-9',
        'description': 'Jurnal lama',
        'journal_type': 'umum',
        'cash_flow_category': 'operasional',
        'account_id': 2,
        'account_code': '31001',
        'account_name': 'Modal',
        'account_type': 'ekuitas',
        'normal_balance': 'kredit',
        'debit': 0,
        'credit': 100,
    }])
    @patch('app.routes.get_accounts', return_value=[{
        'id': 1, 'account_code': '11001', 'account_name': 'Kas',
        'account_type': 'aset', 'normal_balance': 'debit',
    }, {
        'id': 2, 'account_code': '31001', 'account_name': 'Modal',
        'account_type': 'ekuitas', 'normal_balance': 'kredit',
    }])
    def test_journal_history_opens_existing_entry_for_edit(
        self, _get_accounts, _get_journal_lines, _umkm_access_is_valid
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/jurnal?edit=9')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Edit Jurnal', response.data)
        self.assertIn(b'name="journal_id" value="9"', response.data)
        self.assertIn(b'value="1" selected', response.data)
        self.assertIn(b'11001 - Kas', response.data)
        self.assertIn(b'value="100"', response.data)
        self.assertIn(b'id="umkmDeleteJournalModal"', response.data)
        self.assertIn(b'data-umkm-delete-journal', response.data)
        self.assertIn(b'data-print-target="umkmJournalPrint"', response.data)
        self.assertIn(b'.umkm-source-column { min-width:9.5rem; white-space:nowrap; }', response.data)
        self.assertIn(b'flex-wrap:nowrap', response.data)
        self.assertIn(b'<td class="umkm-source-column">', response.data)
        self.assertIn(b'id="umkmToastRegion"', response.data)
        self.assertNotIn(b'onsubmit="return confirm(', response.data)


if __name__ == '__main__':
    unittest.main()
