import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock, patch

from flask import Flask

from app.routes import main_bp
from app.utils import (
    calculate_cart_item_totals, get_transaction_detail, save_transaksi,
)


class ItemDiscountTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = 'test-secret'
        self.app.register_blueprint(main_bp)

    def test_nominal_discount_is_per_unit_and_scales_with_quantity(self):
        item = calculate_cart_item_totals({
            'harga_jual': 50000,
            'jumlah': 2,
            'diskon_tipe': 'nominal',
            'diskon_nilai': 5000,
            'diskon_sumber': 'manual',
        })

        self.assertEqual(item['subtotal_kotor'], 100000)
        self.assertEqual(item['diskon_nominal'], 10000)
        self.assertEqual(item['subtotal'], 90000)

    def test_percentage_discount_calculates_each_line_subtotal(self):
        item = calculate_cart_item_totals({
            'harga_jual': 30000,
            'jumlah': 3,
            'diskon_tipe': 'persen',
            'diskon_nilai': 10,
            'diskon_sumber': 'manual',
        })

        self.assertEqual(item['diskon_per_unit'], 3000)
        self.assertEqual(item['diskon_nominal'], 9000)
        self.assertEqual(item['subtotal'], 81000)

    def test_discount_cannot_exceed_price_or_one_hundred_percent(self):
        for item in (
            {
                'harga_jual': 10000, 'jumlah': 1,
                'diskon_tipe': 'nominal', 'diskon_nilai': 10001,
            },
            {
                'harga_jual': 10000, 'jumlah': 1,
                'diskon_tipe': 'persen', 'diskon_nilai': 100.01,
            },
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                calculate_cart_item_totals(item)

    def test_cart_api_applies_manual_discount_and_returns_net_total(self):
        with patch('app.routes._admin_access_is_valid', return_value=True), \
                patch('app.routes._permissions_for_request', return_value=[]):
            with self.app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 6,
                        'role': 'admin',
                        'cart': [{
                            'id': 5,
                            'harga_jual': 50000,
                            'jumlah': 2,
                            'subtotal': 100000,
                            'stok': 10,
                        }],
                    })
                response = client.post('/update-cart', json={
                    'action': 'discount',
                    'barang_id': 5,
                    'diskon_tipe': 'nominal',
                    'diskon_nilai': 5000,
                })

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result['total'], 90000)
        self.assertEqual(result['cart'][0]['diskon_nominal'], 10000)
        self.assertEqual(result['cart'][0]['subtotal'], 90000)

    def test_member_discount_is_applied_per_item_without_overwriting_manual(
        self,
    ):
        with patch('app.routes._admin_access_is_valid', return_value=True), \
                patch('app.routes._permissions_for_request', return_value=[]), \
                patch('app.routes.get_account_owner_id', return_value=8), \
                patch('app.routes.get_member_by_id', return_value={
                    'id': 11, 'nama': 'Pelanggan', 'diskon_persen': 10,
                }):
            with self.app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 6,
                        'role': 'admin',
                        'cart': [
                            {
                                'id': 5, 'harga_jual': 10000, 'jumlah': 1,
                                'diskon_tipe': 'nominal', 'diskon_nilai': 1000,
                                'diskon_sumber': 'manual',
                            },
                            {
                                'id': 6, 'harga_jual': 20000, 'jumlah': 2,
                                'diskon_tipe': 'none', 'diskon_nilai': 0,
                                'diskon_sumber': 'none',
                            },
                        ],
                    })
                response = client.post('/update-cart', json={
                    'action': 'member_discount',
                    'member_id': 11,
                })

        self.assertEqual(response.status_code, 200)
        cart = response.get_json()['cart']
        self.assertEqual(cart[0]['subtotal'], 9000)
        self.assertEqual(cart[0]['diskon_sumber'], 'manual')
        self.assertEqual(cart[1]['diskon_nominal'], 4000)
        self.assertEqual(cart[1]['subtotal'], 36000)
        self.assertEqual(cart[1]['diskon_sumber'], 'member')

    @patch('app.utils.get_db_connection')
    def test_save_transaction_persists_line_discount(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            ('Kasir Aktif', 8),
            (5, 'Kopi', 'K-1', 25000, 4),
        ]
        cursor.lastrowid = 32
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        saved = save_transaksi(
            'TRX-35', 23, 90000, 'tunai', 90000, 0,
            [{
                'id': 5,
                'harga_jual': 50000,
                'jumlah': 2,
                'diskon_tipe': 'nominal',
                'diskon_nilai': 5000,
                'diskon_sumber': 'manual',
            }]
        )

        self.assertTrue(saved)
        detail_insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO detail_transaksi' in call.args[0]
        )
        self.assertEqual(
            detail_insert.args[1],
            (32, 5, 50000.0, 25000, 2, 'nominal', 5000.0, 10000.0,
             'manual', 90000.0)
        )
        transaction_insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO transaksi' in call.args[0]
        )
        self.assertEqual(transaction_insert.args[1][10:12], (0, 10000.0))
        connection.commit.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_transaction_details_keep_item_and_legacy_discounts_separate(
        self, get_db_connection
    ):
        for header_discount, item_discount, line_subtotal, expected_item, expected_legacy in (
            (1000, 1000, 9000, 1000, 0),
            (1000, 0, 10000, 0, 1000),
        ):
            with self.subTest(header_discount=header_discount, item_discount=item_discount):
                cursor = Mock()
                cursor.fetchone.return_value = {
                    'id': 32,
                    'created_at': datetime(2026, 12, 14, 10, 0),
                    'diskon_nominal': Decimal(str(header_discount)),
                    'diskon_persen': 10,
                    'member_id': 11,
                }
                cursor.fetchall.return_value = [{
                    'nama_barang': 'Kopi',
                    'kode_barang': 'K-1',
                    'jumlah': 2,
                    'harga_saat_transaksi': Decimal('5000'),
                    'subtotal': Decimal(str(line_subtotal)),
                    'diskon_tipe': 'nominal' if item_discount else 'none',
                    'diskon_nilai': Decimal('500') if item_discount else Decimal('0'),
                    'diskon_nominal': Decimal(str(item_discount)),
                    'diskon_sumber': 'manual' if item_discount else 'none',
                }]
                connection = Mock()
                connection.cursor.return_value = cursor
                get_db_connection.return_value = connection

                transaction = get_transaction_detail('TRX-36')

                self.assertEqual(transaction['diskon_produk_nominal'], expected_item)
                self.assertEqual(transaction['diskon_lama_nominal'], expected_legacy)
                self.assertEqual(transaction['subtotal_kotor'], 10000)
                self.assertEqual(transaction['detail'][0]['subtotal'], line_subtotal)

    def test_checkout_uses_discounted_item_subtotal_as_transaction_total(self):
        cursor = Mock()
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.routes._admin_access_is_valid', return_value=True), \
                patch('app.routes._permissions_for_request', return_value=[]), \
                patch('app.routes.get_account_owner_id', return_value=8), \
                patch('app.routes.get_open_cash_shift', return_value=None), \
                patch('app.routes.get_store_settings', return_value={
                    'low_stock_threshold': 10,
                }), \
                patch('app.routes.save_transaksi', return_value=True) as save, \
                patch('app.routes.get_db_connection', return_value=connection):
            with self.app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 6,
                        'role': 'admin',
                        'cart': [{
                            'id': 5,
                            'harga_jual': 50000,
                            'jumlah': 2,
                            'diskon_tipe': 'nominal',
                            'diskon_nilai': 5000,
                            'diskon_sumber': 'manual',
                        }],
                    })
                response = client.post('/checkout', data={
                    'metode_pembayaran': 'tunai',
                    'jumlah_bayar': '90000',
                })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(save.call_args.args[2], 90000)
        self.assertEqual(save.call_args.args[6][0]['subtotal'], 90000)
        self.assertEqual(save.call_args.args[6][0]['diskon_nominal'], 10000)


if __name__ == '__main__':
    unittest.main()
