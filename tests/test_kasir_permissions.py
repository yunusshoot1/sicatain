import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

from app.routes import KASIR_PERMISSION_ORDER, main_bp


class KasirPermissionsTest(unittest.TestCase):
    def create_app(self):
        root = Path(__file__).resolve().parent.parent
        app = Flask(__name__, template_folder=str(root / 'templates'))
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        return app

    @patch('app.routes._load_user_permissions', return_value={})
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=3)
    @patch('app.routes.get_db_connection')
    def test_admin_can_view_per_user_permissions_for_owned_cashiers(
        self, get_db_connection, _get_owner_id, _admin_access, _load_permissions
    ):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [{
                'id': 28,
                'username': 'kasir_satu',
                'nama_lengkap': 'Kasir Satu',
            }],
            [
                {'permission_key': 'pos.access', 'is_allowed': 1},
                {'permission_key': 'reports.view', 'is_allowed': 1},
                {'permission_key': 'cash_shift.access', 'is_allowed': 1},
            ],
            [{'permission_key': 'menu.scanner', 'is_allowed': 0}],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.create_app().test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 3, 'role': 'admin'})
            response = client.get('/kasir-permissions')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Manajemen Hak Akses Kasir', response.data)
        self.assertIn(b'Pilih akun kasir', response.data)
        self.assertIn(b'name="permission:menu.transaksi"', response.data)
        self.assertEqual(cursor.execute.call_args_list[0].args[1], (3,))
        self.assertEqual(len(KASIR_PERMISSION_ORDER), 10)
        page = response.get_data(as_text=True)
        scanner = re.search(
            r'<input[^>]*name="permission:menu\.scanner"[^>]*>',
            page
        )
        self.assertIsNotNone(scanner)
        self.assertNotIn('checked', scanner.group(0))

    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=3)
    @patch('app.routes.get_db_connection')
    def test_admin_saves_only_selected_cashier_permissions(
        self, get_db_connection, _get_owner_id, _admin_access
    ):
        cursor = Mock()
        cursor.fetchall.return_value = [{
            'id': 28,
            'username': 'kasir_satu',
            'nama_lengkap': 'Kasir Satu',
        }]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = self.create_app()
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 3,
                    'role': 'admin',
                    '_csrf_token': 'token-sah',
                })
            form = {
                'csrf_token': 'token-sah',
                'kasir_id': '28',
            }
            form.update({
                f'permission:{permission}': '1'
                for permission in KASIR_PERMISSION_ORDER
                if permission != 'menu.scanner'
            })
            response = client.post('/kasir-permissions', data=form)

        self.assertEqual(response.status_code, 302)
        self.assertIn('kasir_id=28', response.headers['Location'])
        cursor.execute.assert_any_call(
            """SELECT id, username, nama_lengkap FROM users
               WHERE owner_id=%s AND role='kasir' AND deleted_at IS NULL
               ORDER BY nama_lengkap, username""",
            (3,)
        )
        cursor.execute.assert_any_call(
            'DELETE FROM user_permissions WHERE user_id=%s',
            (28,)
        )
        writes = [
            call.args[1]
            for call in cursor.execute.call_args_list
            if 'INSERT INTO user_permissions' in call.args[0]
        ]
        self.assertEqual(len(writes), len(KASIR_PERMISSION_ORDER))
        self.assertTrue(all(values[0] == 28 for values in writes))
        self.assertEqual(
            {values[1]: values[2] for values in writes}['menu.scanner'],
            0
        )
        connection.commit.assert_called_once()

    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=3)
    @patch('app.routes.get_db_connection')
    def test_admin_cannot_change_cashier_from_another_store(
        self, get_db_connection, _get_owner_id, _admin_access
    ):
        cursor = Mock()
        cursor.fetchall.return_value = [{
            'id': 28,
            'username': 'kasir_satu',
            'nama_lengkap': 'Kasir Satu',
        }]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.create_app().test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 3,
                    'role': 'admin',
                    '_csrf_token': 'token-sah',
                })
            response = client.post('/kasir-permissions', data={
                'csrf_token': 'token-sah',
                'kasir_id': '99',
            })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(any(
            'DELETE FROM user_permissions' in call.args[0]
            or 'INSERT INTO user_permissions' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.commit.assert_not_called()

    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_account_owner_id', return_value=3)
    @patch('app.routes.get_db_connection')
    def test_sales_permissions_require_cash_shift_access(
        self, get_db_connection, _get_owner_id, _admin_access
    ):
        cursor = Mock()
        cursor.fetchall.return_value = [{
            'id': 28,
            'username': 'kasir_satu',
            'nama_lengkap': 'Kasir Satu',
        }]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.create_app().test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 3,
                    'role': 'admin',
                    '_csrf_token': 'token-sah',
                })
            response = client.post('/kasir-permissions', data={
                'csrf_token': 'token-sah',
                'kasir_id': '28',
                'permission:menu.transaksi': '1',
            })

        self.assertEqual(response.status_code, 302)
        self.assertIn('kasir_id=28', response.headers['Location'])
        self.assertFalse(any(
            'DELETE FROM user_permissions' in call.args[0]
            or 'INSERT INTO user_permissions' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
