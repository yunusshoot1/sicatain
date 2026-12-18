import unittest
from unittest.mock import Mock, patch

from app.utils import (
    _account_transaction_scope, delete_user, generate_transaction_code,
    get_dashboard_data, get_transactions, save_transaksi,
)


class TransactionHistoryTest(unittest.TestCase):
    @patch('app.utils.datetime')
    def test_generated_transaction_code_has_trx_prefix_and_14_digits(
        self, mock_datetime
    ):
        mock_datetime.now.return_value.strftime.return_value = '20261215000400'

        self.assertEqual(
            generate_transaction_code(),
            'TRX-20261215000400',
        )

    @patch('app.utils.get_db_connection')
    def test_deleting_cashier_removes_transaction_details_and_history(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.rowcount = 1
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertTrue(delete_user(23, owner_id=8))

        executed_calls = cursor.execute.call_args_list
        self.assertIn('FROM kas_shifts', executed_calls[0].args[0])
        self.assertIn('FROM sales_returns r', executed_calls[1].args[0])
        self.assertIn('DELETE dt FROM detail_transaksi dt', executed_calls[2].args[0])
        self.assertEqual(executed_calls[2].args[1], (23,))
        self.assertIn('DELETE t FROM transaksi t', executed_calls[3].args[0])
        self.assertEqual(executed_calls[3].args[1], (23,))
        self.assertIn('DELETE FROM users', executed_calls[5].args[0])
        connection.commit.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_cashier_with_returned_sale_keeps_transaction_history(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [None, {'1': 1}]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertFalse(delete_user(23, owner_id=8))

        self.assertFalse(any(
            'DELETE dt FROM detail_transaksi dt' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        self.assertFalse(any(
            'DELETE FROM users' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    @patch('app.utils.get_db_connection')
    def test_cashier_with_an_open_shift_cannot_be_deleted(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 42}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        self.assertFalse(delete_user(23, owner_id=8))

        self.assertEqual(len(cursor.execute.call_args_list), 1)
        self.assertIn('FROM kas_shifts', cursor.execute.call_args.args[0])
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    def test_account_scope_includes_transactions_for_deleted_users(self):
        scope, params = _account_transaction_scope(8)

        self.assertIn('owner_id = %s', scope)
        self.assertIn('user_id IN', scope)
        self.assertEqual(params, (8, 8, 8))

    @patch('app.utils.get_db_connection')
    def test_dashboard_returns_recent_completed_transactions_with_details(
        self, get_db_connection
    ):
        transaction = {
            'kode_transaksi': 'AB12CD34EF',
            'nama_pelanggan': 'Pelanggan',
            'nama_kasir': 'Kasir',
        }
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'count': 2},
            {'total': 25000},
            {'total': 3},
            {'count': 8},
            {'count': 4},
            {'count': 1},
        ]
        cursor.fetchall.return_value = [transaction]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        data = get_dashboard_data(user_id=8, inventory_user_id=8)

        self.assertEqual(data['transaksi_terakhir'], [transaction])
        query, params = cursor.execute.call_args.args
        self.assertIn('t.nama_pelanggan', query)
        self.assertIn('t.nama_kasir', query)
        self.assertIn("t.status = 'selesai'", query)
        self.assertIn('ORDER BY t.created_at DESC', query)
        self.assertIn('LIMIT 5', query)
        self.assertEqual(params, (8, 8, 8))
        connection.close.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_save_transaction_keeps_cashier_and_owner_snapshots(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            ('Kasir Aktif', 8), (5, 'Kopi', 'K-1', 2500, 4)
        ]
        cursor.lastrowid = 32
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        saved = save_transaksi(
            'TRX-32', 23, 2500, 'tunai', 3000, 500,
            [{
                'id': 5,
                'harga_jual': 2500,
                'jumlah': 1,
                'subtotal': 2500,
            }]
        )

        self.assertTrue(saved)
        insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO transaksi' in call.args[0]
        )
        self.assertEqual(insert.args[1][:4], ('TRX-32', 23, 8, 'Kasir Aktif'))
        stock_update = next(
            call for call in cursor.execute.call_args_list
            if 'UPDATE barang SET stok' in call.args[0]
        )
        self.assertEqual(stock_update.args[1], (3, 5, 8, 4))
        stock_log = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO stock_mutations' in call.args[0]
        )
        self.assertEqual(
            stock_log.args[1][4:10],
            ('sale', 0, 1, 4, 3, 'Penjualan TRX-32')
        )
        self.assertEqual(stock_log.args[1][10], 'TRX-32')
        connection.commit.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_save_transaction_links_the_active_cash_shift(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            ('Kasir Aktif', 8), (41,), (5, 'Kopi', 'K-1', 2500, 4)
        ]
        cursor.lastrowid = 32
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        saved = save_transaksi(
            'TRX-33', 23, 2500, 'tunai', 3000, 500,
            [{'id': 5, 'harga_jual': 2500, 'jumlah': 1, 'subtotal': 2500}],
            shift_id=41
        )

        self.assertTrue(saved)
        insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT INTO transaksi' in call.args[0]
        )
        self.assertEqual(insert.args[1][-1], 41)
        shift_check = next(
            call for call in cursor.execute.call_args_list
            if 'FROM kas_shifts' in call.args[0]
        )
        self.assertEqual(shift_check.args[1], (41, 23, 8))
        connection.commit.assert_called_once()

    @patch('app.utils.get_db_connection')
    def test_save_transaction_rolls_back_if_stock_is_insufficient(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            ('Kasir Aktif', 8), (5, 'Kopi', 'K-1', 2500, 0)
        ]
        cursor.lastrowid = 32
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        saved = save_transaksi(
            'TRX-34', 23, 2500, 'tunai', 2500, 0,
            [{'id': 5, 'harga_jual': 2500, 'jumlah': 1, 'subtotal': 2500}]
        )

        self.assertFalse(saved)
        self.assertFalse(any(
            'INSERT INTO stock_mutations' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    @patch('app.utils.get_db_connection')
    def test_transaction_history_includes_rows_without_user_accounts(
        self, get_db_connection
    ):
        historical_transaction = {
            'id': 32,
            'user_id': None,
            'owner_id': 8,
            'nama_kasir': 'Kasir yang dihapus',
        }
        cursor = Mock()
        cursor.fetchall.return_value = [historical_transaction]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        transactions = get_transactions(user_id=8)

        self.assertEqual(transactions, [historical_transaction])
        query, params = cursor.execute.call_args.args
        self.assertIn('LEFT JOIN users', query)
        self.assertIn('COALESCE(t.nama_kasir', query)
        self.assertEqual(params, (8, 8, 8, 50))


if __name__ == '__main__':
    unittest.main()
