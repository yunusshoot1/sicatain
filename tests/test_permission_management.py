import unittest
from unittest.mock import Mock, patch

from flask import Flask

from app.routes import (
    KASIR_NEW_PERMISSION_KEYS,
    KASIR_PERMISSION_KEYS,
    ROUTE_PERMISSIONS,
    _load_user_permissions,
    _permission_for_endpoint,
    _role_has_permission,
    main_bp,
)


class PermissionManagementTest(unittest.TestCase):
    def test_scanner_and_transaction_have_separate_permissions(self):
        self.assertEqual(_permission_for_endpoint('main.transaksi'), 'menu.transaksi')
        self.assertEqual(_permission_for_endpoint('main.scanner'), 'menu.scanner')
        self.assertEqual(_permission_for_endpoint('main.scan_barcode'), 'menu.scanner')
        self.assertIn('feature.scanner_camera', ROUTE_PERMISSIONS)
        self.assertIn('feature.scanner_external', ROUTE_PERMISSIONS)

    def test_supplier_return_is_a_cashier_permission(self):
        self.assertEqual(
            _permission_for_endpoint('main.retur_supplier'),
            'menu.retur_supplier'
        )
        self.assertIn('menu.retur_supplier', KASIR_PERMISSION_KEYS)
        self.assertIn('main.retur_supplier', ROUTE_PERMISSIONS['menu.retur_supplier'])

    def test_stock_mutation_history_is_an_admin_permission(self):
        self.assertEqual(
            _permission_for_endpoint('main.mutasi_stok'),
            'menu.mutasi_stok'
        )
        self.assertIn('main.mutasi_stok', ROUTE_PERMISSIONS['menu.mutasi_stok'])
        self.assertNotIn('menu.mutasi_stok', KASIR_PERMISSION_KEYS)

    @patch('app.routes.get_db_connection')
    def test_user_override_is_scoped_and_inherits_legacy_defaults(self, get_db_connection):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [
                {'permission_key': 'pos.access', 'is_allowed': 1},
                {'permission_key': 'inventory.manage', 'is_allowed': 1},
            ],
            [{'permission_key': 'menu.scanner', 'is_allowed': 0}],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        permissions = _load_user_permissions('admin', 17)

        self.assertFalse(permissions['menu.scanner'])
        self.assertTrue(permissions['menu.transaksi'])
        self.assertTrue(permissions['menu.barcode_produk'])
        cursor.execute.assert_any_call(
            'SELECT permission_key,is_allowed FROM user_permissions WHERE user_id=%s',
            (17,)
        )
        connection.close.assert_called_once()

    @patch('app.routes.get_db_connection')
    def test_cashier_permissions_apply_per_user_and_new_features_default_off(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [
                {'permission_key': 'pos.access', 'is_allowed': 1},
                {'permission_key': 'reports.view', 'is_allowed': 0},
                {'permission_key': 'inventory.manage', 'is_allowed': 1},
            ],
            [
                {'permission_key': 'menu.transaksi', 'is_allowed': 0},
                {'permission_key': 'menu.barang', 'is_allowed': 1},
            ],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        permissions = _load_user_permissions('kasir', 28)

        self.assertFalse(permissions['menu.transaksi'])
        self.assertTrue(permissions['menu.scanner'])
        self.assertFalse(permissions['menu.riwayat_transaksi'])
        self.assertTrue(permissions['menu.barang'])
        self.assertTrue(all(not permissions[key] for key in KASIR_NEW_PERMISSION_KEYS - {'menu.barang'}))
        cursor.execute.assert_any_call(
            'SELECT permission_key,is_allowed FROM user_permissions WHERE user_id=%s',
            (28,)
        )

    @patch('app.routes.get_db_connection')
    def test_cashier_direct_route_check_uses_the_user_override(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = {'is_allowed': 0}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertFalse(_role_has_permission('kasir', 'menu.kas_shift', 28))
        cursor.execute.assert_called_once_with(
            'SELECT is_allowed FROM user_permissions WHERE user_id=%s AND permission_key=%s',
            (28, 'menu.kas_shift')
        )

    @patch('app.routes._role_has_permission', return_value=False)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_disabled_scanner_permission_rejects_direct_route_access(
        self, _access_is_valid, has_permission
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 17, 'role': 'admin'})
            response = client.get('/scanner')

        self.assertEqual(response.status_code, 403)
        has_permission.assert_called_once_with('admin', 'menu.scanner', 17)

    @patch('app.routes._role_has_permission', return_value=False)
    @patch('app.routes._cashier_access_is_valid', return_value=True)
    def test_disabled_cash_shift_permission_rejects_direct_cashier_access(
        self, _access_is_valid, has_permission
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 28, 'role': 'kasir'})
            response = client.get('/kas-shift')

        self.assertEqual(response.status_code, 403)
        has_permission.assert_called_once_with('kasir', 'menu.kas_shift', 28)

    @patch('app.routes._role_has_permission', return_value=False)
    @patch('app.routes._cashier_access_is_valid', return_value=True)
    def test_disabled_supplier_return_permission_rejects_direct_cashier_access(
        self, _access_is_valid, has_permission
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 28, 'role': 'kasir'})
            response = client.get('/retur-supplier')

        self.assertEqual(response.status_code, 403)
        has_permission.assert_called_once_with('kasir', 'menu.retur_supplier', 28)

    @patch('app.routes._role_has_permission', return_value=False)
    @patch('app.routes._cashier_access_is_valid', return_value=True)
    def test_cashier_cannot_open_admin_stock_mutation_page(
        self, _access_is_valid, has_permission
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 28, 'role': 'kasir'})
            response = client.get('/mutasi-stok')

        self.assertEqual(response.status_code, 403)
        has_permission.assert_called_once_with('kasir', 'menu.mutasi_stok', 28)

    @patch(
        'app.routes._role_has_permission',
        side_effect=lambda role, permission, user_id: permission == 'menu.scanner'
    )
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_scanner_permission_keeps_its_shared_cart_actions_available(
        self, _access_is_valid, has_permission
    ):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 17, 'role': 'admin'})
            transaksi_page = client.get('/transaksi')
            cart_action = client.post('/update-cart', json={})

        self.assertEqual(transaksi_page.status_code, 403)
        self.assertEqual(cart_action.status_code, 400)
        self.assertTrue(any(
            call.args[1] == 'menu.scanner'
            for call in has_permission.call_args_list
        ))

    @patch('app.routes.get_db_connection')
    def test_permission_page_renders_independent_menu_switches(self, get_db_connection):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [{'id': 17, 'username': 'admin_satu', 'nama_lengkap': 'Admin Satu'}],
            [{'permission_key': 'pos.access', 'is_allowed': 1}],
            [{'permission_key': 'menu.scanner', 'is_allowed': 0}],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 1, 'role': 'web_admin'})
            response = client.get('/role-permissions?admin_id=17')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Hak Akses per Admin', response.data)
        self.assertIn(b'name="permission:menu.transaksi"', response.data)
        self.assertIn(b'name="permission:menu.scanner"', response.data)
        self.assertIn(b'name="permission:feature.scanner_camera"', response.data)
        self.assertIn(b'name="permission:feature.scanner_external"', response.data)
        self.assertIn(b'name="permission:menu.mutasi_stok"', response.data)
        self.assertIn(b'Pilih akun admin', response.data)

    @patch('app.routes.get_db_connection')
    def test_saving_permissions_only_changes_the_selected_admin(self, get_db_connection):
        admin_id = 17
        cursor = Mock()
        cursor.fetchall.return_value = [{
            'id': admin_id,
            'username': 'admin_satu',
            'nama_lengkap': 'Admin Satu',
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
                    'user_id': 1,
                    'role': 'web_admin',
                    '_csrf_token': 'valid-token',
                })
            form = {
                'csrf_token': 'valid-token',
                'admin_id': str(admin_id),
            }
            form.update({
                f'permission:{permission}': '1'
                for permission in ROUTE_PERMISSIONS
                if permission != 'menu.scanner'
            })
            response = client.post('/role-permissions', data=form)

        self.assertEqual(response.status_code, 302)
        self.assertIn('admin_id=17', response.headers['Location'])
        cursor.execute.assert_any_call(
            'DELETE FROM user_permissions WHERE user_id=%s',
            (admin_id,)
        )
        writes = [
            call.args[1]
            for call in cursor.execute.call_args_list
            if 'INSERT INTO user_permissions' in call.args[0]
        ]
        self.assertEqual(len(writes), len(ROUTE_PERMISSIONS))
        self.assertTrue(all(values[0] == admin_id for values in writes))
        stored_permissions = {values[1]: values[2] for values in writes}
        self.assertEqual(stored_permissions['menu.transaksi'], 1)
        self.assertEqual(stored_permissions['menu.scanner'], 0)
        connection.commit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
