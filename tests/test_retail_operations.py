import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from app.retail import (
    add_cash_movement,
    adjust_stock,
    close_cash_shift,
    get_cash_shift_page_data,
    save_purchase,
    save_sales_return,
    save_supplier_return,
)
from flask import Flask
from app.routes import main_bp


class RetailOperationsTest(unittest.TestCase):
    def test_resellable_sales_return_restocks_and_posts_refund_journal(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            None,
            {
                'id': 9, 'kode_transaksi': 'TRX-9', 'status': 'selesai',
                'metode_pembayaran': 'tunai',
            },
            {
                'id': 4, 'barang_id': 5, 'jumlah': 3,
                'subtotal': Decimal('100.00'), 'unit_cost': Decimal('10.00'),
                'nama_barang': 'Kopi', 'kode_barang': 'K-1', 'stok': 8,
            },
            {'returned_quantity': 0, 'refunded_total': Decimal('0.00')},
        ]
        cursor.lastrowid = 35
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.retail.get_db_connection', return_value=connection), \
                patch('app.retail.record_stock_mutation') as stock_mutation, \
                patch('app.retail.post_sales_return_journal', return_value=(88, True)) as journal:
            return_id, refund = save_sales_return(
                2, 6, '9', '4', '1', 'resellable', 'Kemasan rusak',
                'request-key-12345678901234567890', actor_name='Kasir',
                actor_role='kasir',
            )

        self.assertEqual(return_id, 35)
        self.assertEqual(refund, Decimal('33.33'))
        stock_update = next(
            call for call in cursor.execute.call_args_list
            if 'UPDATE barang SET stok = %s' in call.args[0]
        )
        self.assertEqual(stock_update.args[1], (9, 5, 2))
        stock_mutation.assert_called_once()
        self.assertEqual(stock_mutation.call_args.args[5], 'sales_return')
        journal.assert_called_once_with(
            cursor, 2, 35, 9, Decimal('33.33'), 'tunai',
            Decimal('10.00'), True, 'Kemasan rusak',
        )
        connection.commit.assert_called_once()

    def test_damaged_sales_return_does_not_change_sellable_stock(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            None,
            {'id': 9, 'status': 'selesai', 'metode_pembayaran': 'transfer'},
            {
                'id': 4, 'barang_id': 5, 'jumlah': 1,
                'subtotal': Decimal('50.00'), 'unit_cost': Decimal('20.00'),
                'nama_barang': 'Barang', 'kode_barang': 'B-1', 'stok': 4,
            },
            {'returned_quantity': 0, 'refunded_total': Decimal('0.00')},
        ]
        cursor.lastrowid = 36
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.retail.get_db_connection', return_value=connection), \
                patch('app.retail.record_stock_mutation') as stock_mutation, \
                patch('app.retail.post_sales_return_journal', return_value=(89, True)) as journal:
            save_sales_return(
                2, 6, '9', '4', '1', 'damaged', 'Barang cacat',
                'request-key-22345678901234567890',
            )

        self.assertFalse(any(
            'UPDATE barang SET stok = %s' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        stock_mutation.assert_not_called()
        self.assertFalse(journal.call_args.args[7])
        connection.commit.assert_called_once()

    def test_sales_return_rejects_quantity_above_original_sale_quantity(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            None,
            {'id': 9, 'status': 'selesai', 'metode_pembayaran': 'tunai'},
            {
                'id': 4, 'barang_id': 5, 'jumlah': 2,
                'subtotal': Decimal('50.00'), 'unit_cost': Decimal('20.00'),
                'nama_barang': 'Barang', 'kode_barang': 'B-1', 'stok': 4,
            },
            {'returned_quantity': 1, 'refunded_total': Decimal('25.00')},
        ]
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.retail.get_db_connection', return_value=connection), \
                patch('app.retail.post_sales_return_journal') as journal:
            with self.assertRaisesRegex(ValueError, 'melebihi sisa'):
                save_sales_return(
                    2, 6, '9', '4', '2', 'resellable', 'Rusak',
                    'request-key-32345678901234567890',
                )

        journal.assert_not_called()
        connection.rollback.assert_called_once()

    def test_sales_return_request_key_prevents_duplicate_posting(self):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 35, 'total_refund': Decimal('33.33')
        }
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.retail.get_db_connection', return_value=connection), \
                patch('app.retail.post_sales_return_journal') as journal, \
                patch('app.retail.record_stock_mutation') as stock_mutation:
            return_id, refund = save_sales_return(
                2, 6, '9', '4', '1', 'resellable', 'Kemasan rusak',
                'request-key-12345678901234567890',
            )

        self.assertEqual((return_id, refund), (35, Decimal('33.33')))
        self.assertEqual(cursor.execute.call_count, 1)
        journal.assert_not_called()
        stock_mutation.assert_not_called()
        connection.commit.assert_called_once()

    def test_cashier_cannot_checkout_without_an_open_shift(self):
        app = Flask(__name__)
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with patch('app.routes._cashier_access_is_valid', return_value=True), \
                patch('app.routes._role_has_permission', return_value=True), \
                patch('app.routes.get_account_owner_id', return_value=2), \
                patch('app.routes.get_open_cash_shift', return_value=None), \
                patch('app.routes.save_transaksi') as save_transaksi:
            with app.test_client() as client:
                with client.session_transaction() as browser_session:
                    browser_session.update({
                        'user_id': 6,
                        'role': 'kasir',
                        'cart': [{
                            'id': 5,
                            'harga_jual': 25000,
                            'jumlah': 1,
                            'subtotal': 25000,
                        }],
                    })
                response = client.post('/checkout', data={
                    'metode_pembayaran': 'tunai',
                    'jumlah_bayar': '25000',
                })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/kas-shift'))
        save_transaksi.assert_not_called()

    @patch('app.retail.get_db_connection')
    def test_cash_in_is_recorded_for_drawer(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 14}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        add_cash_movement(
            6, 2, 'in', 'Rp 50.000', 'Uang kembalian awal'
        )

        insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO kas_shift_movements' in call.args[0]
        )
        self.assertEqual(
            insert.args[1],
            (14, 'in', 'kas_in', Decimal('50000.00'), 'Uang kembalian awal')
        )
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_supplier_expense_uses_generic_cash_out_movement(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 14}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        add_cash_movement(
            6, 2, 'out', 'Rp 75.000', 'Pembayaran supplier Toko Bahan'
        )

        insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO kas_shift_movements' in call.args[0]
        )
        self.assertEqual(
            insert.args[1],
            (
                14, 'out', 'kas_out',
                Decimal('75000.00'),
                'Pembayaran supplier Toko Bahan',
            )
        )
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_close_shift_reconciles_opening_cash_sales_and_movements(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 14, 'opening_cash': Decimal('100000.00')},
            {
                'laci_in': Decimal('25000.00'),
                'laci_out': Decimal('5000.00'),
            },
            {
                'cash_sales': Decimal('180000.00'),
                'noncash_sales': Decimal('75000.00'),
                'qris_sales': Decimal('50000.00'),
                'transfer_sales': Decimal('25000.00'),
            },
        ]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = close_cash_shift(6, 2, 'Rp 310.000')

        self.assertEqual(result, {
            'expected_cash': Decimal('300000.00'),
            'counted_cash': Decimal('310000.00'),
            'cash_difference': Decimal('10000.00'),
            'expected_laci': Decimal('300000.00'),
            'counted_laci': Decimal('310000.00'),
        })
        update = cursor.execute.call_args_list[-1]
        self.assertIn("SET status = 'closed'", update.args[0])
        self.assertEqual(
            update.args[1],
            (
                Decimal('180000.00'), Decimal('75000.00'),
                Decimal('300000.00'), Decimal('310000.00'),
                Decimal('10000.00'),
                Decimal('300000.00'), Decimal('310000.00'),
                14
            )
        )
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_active_shift_separates_noncash_sales_from_drawer_cash(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 14, 'opening_cash': Decimal('100000.00')},
            {
                'cash_in': Decimal('25000.00'),
                'cash_out': Decimal('5000.00'),
            },
            {
                'cash_sales': Decimal('180000.00'),
                'noncash_sales': Decimal('75000.00'),
                'qris_sales': Decimal('50000.00'),
                'transfer_sales': Decimal('25000.00'),
                'transaction_count': 4,
            },
        ]
        cursor.fetchall.side_effect = [[], []]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        _shift, summary, _movements, _history = get_cash_shift_page_data(
            2, 6, 'kasir'
        )

        self.assertEqual(summary['cash_sales'], Decimal('180000.00'))
        self.assertEqual(summary['noncash_sales'], Decimal('75000.00'))
        self.assertEqual(summary['qris_sales'], Decimal('50000.00'))
        self.assertEqual(summary['transfer_sales'], Decimal('25000.00'))
        self.assertEqual(summary['cash_in'], Decimal('25000.00'))
        self.assertEqual(summary['cash_out'], Decimal('5000.00'))
        self.assertEqual(summary['expected_laci'], Decimal('300000.00'))
        self.assertEqual(summary['expected_cash'], Decimal('300000.00'))

    @patch('app.retail.get_db_connection')
    def test_purchase_records_lines_and_increases_only_store_product_stock(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 9},
            {'id': 5, 'nama_barang': 'Kopi', 'kode_barang': 'K-1', 'stok': 4},
            {'id': 7, 'nama_barang': 'Gula', 'kode_barang': 'G-1', 'stok': 2},
        ]
        cursor.lastrowid = 32
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        purchase_id, total = save_purchase(
            2, 6, '9',
            [
                {'barang_id': '5', 'jumlah': '3', 'harga_beli': '12.500'},
                {'barang_id': '7', 'jumlah': '2', 'harga_beli': '8.000'},
            ],
            'Belanja pagi', actor_name='Admin Toko', actor_role='admin'
        )

        self.assertEqual(purchase_id, 32)
        self.assertEqual(total, Decimal('53500.00'))
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        purchase_insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO purchases' in call.args[0]
        )
        self.assertEqual(purchase_insert.args[1], (2, 9, 6, Decimal('53500.00'), 'Belanja pagi'))
        stock_updates = [
            call for call in cursor.execute.call_args_list
            if 'SET stok = stok +' in call.args[0]
        ]
        self.assertEqual(stock_updates[0].args[1], (3, Decimal('12500.00'), 5, 2))
        self.assertEqual(stock_updates[1].args[1], (2, Decimal('8000.00'), 7, 2))
        self.assertEqual(sum('INSERT INTO purchase_items' in sql for sql in statements), 2)
        stock_logs = [
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        ]
        self.assertEqual(len(stock_logs), 2)
        self.assertEqual(stock_logs[0].args[1][4:10], ('purchase', 3, 0, 4, 7, 'Belanja pagi'))
        self.assertEqual(stock_logs[0].args[1][11:14], (6, 'Admin Toko', 'admin'))
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_purchase_rejects_products_outside_store_and_rolls_back(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.assertRaisesRegex(ValueError, 'tidak ditemukan di toko ini'):
            save_purchase(
                2, 6, None,
                [{'barang_id': 5, 'jumlah': 1, 'harga_beli': 1000}],
                ''
            )

        query, params = cursor.execute.call_args.args
        self.assertIn('WHERE id = %s AND user_id = %s', query)
        self.assertEqual(params, (5, 2))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    @patch('app.retail.get_db_connection')
    def test_purchase_rejects_invalid_input_before_opening_database(self, get_db_connection):
        with self.assertRaisesRegex(ValueError, 'lebih dari nol'):
            save_purchase(
                2, 6, None,
                [{'barang_id': 5, 'jumlah': 0, 'harga_beli': 1000}],
                ''
            )
        get_db_connection.assert_not_called()

    @patch('app.retail.get_db_connection')
    def test_supplier_return_records_item_and_reduces_stock(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 9},
            {
                'id': 5,
                'nama_barang': 'Susu UHT',
                'kode_barang': 'S-1',
                'harga_beli': Decimal('12500.00'),
                'stok': 8,
            },
        ]
        cursor.lastrowid = 31
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        return_id, total = save_supplier_return(
            2, 6, '9', '5', '3', 'Barang kedaluwarsa',
            actor_name='Kasir Satu', actor_role='kasir'
        )

        self.assertEqual(return_id, 31)
        self.assertEqual(total, Decimal('37500.00'))
        return_insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO supplier_returns' in call.args[0]
        )
        self.assertEqual(
            return_insert.args[1],
            (
                2, 9, 6, 5, 'Susu UHT', 'S-1', 3,
                Decimal('12500.00'), Decimal('37500.00'),
                'Barang kedaluwarsa',
            )
        )
        stock_update = next(
            call for call in cursor.execute.call_args_list
            if 'UPDATE barang' in call.args[0]
        )
        self.assertEqual(stock_update.args[1], (3, 5, 2, 3))
        stock_log = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        )
        self.assertEqual(
            stock_log.args[1][4:10],
            ('supplier_return', 0, 3, 8, 5, 'Barang kedaluwarsa')
        )
        self.assertEqual(stock_log.args[1][11:14], (6, 'Kasir Satu', 'kasir'))
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_supplier_return_cannot_exceed_available_stock(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 9},
            {
                'id': 5,
                'nama_barang': 'Susu UHT',
                'kode_barang': 'S-1',
                'harga_beli': Decimal('12500.00'),
                'stok': 2,
            },
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.assertRaisesRegex(ValueError, 'melebihi stok'):
            save_supplier_return(2, 6, '9', '5', '3', 'Barang kedaluwarsa')

        self.assertFalse(any(
            'INSERT INTO supplier_returns' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    @patch('app.retail.get_db_connection')
    def test_manual_stock_adjustment_records_before_after_and_actor(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 5, 'nama_barang': 'Susu', 'kode_barang': 'S-1', 'stok': 8
        }
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = adjust_stock(2, 6, 'Admin Toko', 'admin', '5', 'out', '3', 'Rusak')

        self.assertEqual(result, {
            'nama_barang': 'Susu', 'stock_before': 8, 'stock_after': 5
        })
        stock_update = next(
            call for call in cursor.execute.call_args_list
            if 'UPDATE barang SET stok' in call.args[0]
        )
        self.assertEqual(stock_update.args[1], (5, 5, 2, 8))
        stock_log = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        )
        self.assertEqual(
            stock_log.args[1][4:10],
            ('adjustment_out', 0, 3, 8, 5, 'Rusak')
        )
        self.assertEqual(stock_log.args[1][11:14], (6, 'Admin Toko', 'admin'))
        connection.commit.assert_called_once()

    @patch('app.retail.get_db_connection')
    def test_manual_stock_adjustment_requires_reason_and_prevents_negative_stock(
        self, get_db_connection
    ):
        with self.assertRaisesRegex(ValueError, 'Catatan wajib'):
            adjust_stock(2, 6, 'Admin Toko', 'admin', 5, 'in', 1, '')
        get_db_connection.assert_not_called()

        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 5, 'nama_barang': 'Susu', 'kode_barang': 'S-1', 'stok': 2
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection
        with self.assertRaisesRegex(ValueError, 'melebihi stok'):
            adjust_stock(2, 6, 'Admin Toko', 'admin', 5, 'out', 3, 'Rusak')
        self.assertFalse(any(
            'INSERT INTO stock_mutations' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
