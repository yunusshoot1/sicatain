import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

from app.routes import main_bp
from app.utils import add_barcode_produk, add_barang, update_barcode_produk, update_barang


class StockMutationTest(unittest.TestCase):
    @patch('app.utils.get_db_connection')
    def test_new_product_stock_is_logged_with_reason_and_actor(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.lastrowid = 15
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertTrue(add_barang(
            'K-1', 'Kopi', 2, 1000, 1500, 4, 'EAN-1', None,
            user_id=8, stock_reason='Saldo awal toko',
            actor_id=17, actor_name='Admin Toko', actor_role='admin'
        ))

        stock_log = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        )
        self.assertEqual(
            stock_log.args[1][4:10],
            ('opening_balance', 4, 0, 0, 4, 'Saldo awal toko')
        )
        self.assertEqual(stock_log.args[1][11:14], (17, 'Admin Toko', 'admin'))
        connection.commit.assert_called_once()

    @patch('app.utils.generate_unique_ean13', return_value='1234567890123')
    @patch('app.utils.get_db_connection')
    def test_barcode_product_initial_stock_is_logged(
        self, get_db_connection, _generate_barcode
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 2}
        cursor.lastrowid = 15
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertEqual(add_barcode_produk(
            'Kopi', 2, 1000, 1500, 3, 1, None, user_id=8,
            stock_reason='Stok awal', actor_id=17,
            actor_name='Admin Toko', actor_role='admin'
        ), '1234567890123')

        stock_log = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        )
        self.assertEqual(stock_log.args[1][4:10], (
            'opening_balance', 3, 0, 0, 3, 'Stok awal'
        ))
        connection.commit.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_product_edit_cannot_change_stock(self, get_db_connection):
        cursor = Mock()
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertTrue(update_barang(
            15, 'K-1', 'Kopi', 2, 1000, 1500, 'EAN-1', None, user_id=8
        ))

        query = cursor.execute.call_args.args[0].lower()
        self.assertNotRegex(query, r'\bstok\s*=')

    @patch('app.utils.get_db_connection')
    def test_barcode_product_edit_cannot_change_inventory_stock(
        self, get_db_connection
    ):
        barcode_cursor = Mock()
        barcode_cursor.fetchone.return_value = {'ean13': '1234567890123'}
        barcode_cursor.rowcount = 1
        barcode_connection = Mock()
        barcode_connection.cursor.return_value = barcode_cursor

        product_cursor = Mock()
        product_cursor.fetchone.return_value = {'id': 15}
        product_connection = Mock()
        product_connection.cursor.return_value = product_cursor
        get_db_connection.side_effect = [barcode_connection, product_connection]

        self.assertTrue(update_barcode_produk(
            3, 'Kopi Baru', 2, 1000, 1500, 2, None, user_id=8
        ))

        barcode_update = next(
            call.args[0] for call in barcode_cursor.execute.call_args_list
            if 'UPDATE barcode_produk' in call.args[0]
        )
        product_update = next(
            call.args[0] for call in product_cursor.execute.call_args_list
            if 'UPDATE barang' in call.args[0]
        )
        self.assertNotRegex(barcode_update.lower(), r'\bstok\s*=')
        self.assertNotRegex(product_update.lower(), r'\bstok\s*=')

    @patch('app.routes.get_all_barang', return_value=[{
        'id': 15, 'nama_barang': 'Kopi', 'stok': 4,
    }])
    @patch('app.routes.get_stock_mutations', return_value=[{
        'id': 22,
        'barang_id': 15,
        'nama_barang': 'Kopi',
        'kode_barang': 'K-1',
        'mutation_type': 'adjustment_out',
        'quantity_in': 0,
        'quantity_out': 1,
        'stock_before': 5,
        'stock_after': 4,
        'reason': 'Kemasan rusak',
        'reference_code': 'MUTASI MANUAL',
        'user_name': 'Admin Toko',
        'user_role': 'admin',
        'created_at': datetime(2026, 12, 14, 14, 30),
    }])
    @patch('app.routes.get_account_owner_id', return_value=8)
    @patch('app.routes._load_user_permissions', return_value={'menu.mutasi_stok': True})
    @patch('app.routes._role_has_permission', return_value=True)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes.get_subscription_for_owner', return_value=None)
    def test_history_page_renders_stock_fields_and_adjustment_form(
        self, _subscription, _access, _permission, _load_permissions,
        _owner_id, _get_mutations, _get_products
    ):
        app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates')
        )
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)

        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 17,
                    'role': 'admin',
                    'nama_lengkap': 'Admin Toko',
                })
            response = client.get('/mutasi-stok')

        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Riwayat Mutasi Stok', page)
        self.assertIn('class="page-heading"', page)
        self.assertIn('stock-mutation-panel', page)
        self.assertIn('page-heading-icon', page)
        self.assertIn('name="direction"', page)
        self.assertIn('name="quantity"', page)
        self.assertIn('name="reason"', page)
        self.assertIn('Kemasan rusak', page)
        self.assertIn('Stok Masuk', page)
        self.assertIn('Stok Keluar', page)
        self.assertIn('Admin Toko', page)


if __name__ == '__main__':
    unittest.main()
