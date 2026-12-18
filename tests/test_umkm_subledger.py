import unittest
from decimal import Decimal
from unittest.mock import ANY, Mock, patch

from flask import Flask

from app.accounting import get_subledger_data, post_subledger_transaction
from app.routes import main_bp


class UmkmSubledgerTest(unittest.TestCase):
    @patch('app.accounting.get_db_connection')
    def test_subledger_returns_party_totals_and_running_balances(self, get_db_connection):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [
                {'id': 5, 'name': 'Toko A', 'balance': Decimal('150.00')},
                {'id': 6, 'name': 'Toko B', 'balance': Decimal('0.00')},
            ],
            [
                {
                    'id': 10, 'party_id': 5, 'party_name': 'Toko A',
                    'transaction_type': 'invoice', 'entry_date': '2026-11-01',
                    'reference': 'I-1', 'description': 'Tagihan',
                    'amount': Decimal('200.00'), 'journal_id': 20,
                },
                {
                    'id': 11, 'party_id': 5, 'party_name': 'Toko A',
                    'transaction_type': 'payment', 'entry_date': '2026-11-02',
                    'reference': 'P-1', 'description': 'Bayar sebagian',
                    'amount': Decimal('50.00'), 'journal_id': 21,
                },
            ],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        data = get_subledger_data(7, 'customer')

        self.assertEqual(data['total_balance'], Decimal('150.00'))
        self.assertEqual(data['entries'][0]['running_balance'], Decimal('150.00'))
        self.assertEqual(data['entries'][1]['running_balance'], Decimal('200.00'))
        connection.close.assert_called_once()

    @patch('app.accounting.get_db_connection')
    def test_receivable_invoice_posts_balanced_journal(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 3},
            {'id': 4, 'account_code': '41001', 'account_type': 'pendapatan', 'normal_balance': 'kredit'},
        ]
        cursor.fetchall.return_value = []
        cursor.lastrowid = 77
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        entry_id = post_subledger_transaction(
            owner_id=7,
            party_type='customer',
            transaction_type='invoice',
            party_name='Toko A',
            entry_date='2026-11-17',
            reference='INV-1',
            description='Penjualan kredit',
            amount='2000000',
            account_id='4',
            cash_flow_category='operasional',
        )

        self.assertEqual(entry_id, 77)
        cursor.executemany.assert_called_once_with(
            ANY,
            [
                (77, 3, Decimal('2000000.00'), Decimal('0.00')),
                (77, 4, Decimal('0.00'), Decimal('2000000.00')),
            ]
        )
        self.assertTrue(any(
            'source_type' in call.args[0] and 'umkm_journals' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.commit.assert_called_once()

    @patch('app.accounting.get_db_connection')
    def test_payable_invoice_debits_expense_and_credits_trade_payables(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 14},
            {'id': 15, 'account_code': '51001', 'account_type': 'beban', 'normal_balance': 'debit'},
        ]
        cursor.fetchall.return_value = []
        cursor.lastrowid = 88
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        post_subledger_transaction(
            owner_id=7,
            party_type='supplier',
            transaction_type='invoice',
            party_name='Supplier A',
            entry_date='2026-11-17',
            reference='BILL-1',
            description='Pembelian kredit',
            amount='2000000',
            account_id='15',
            cash_flow_category='operasional',
        )

        cursor.executemany.assert_called_once_with(
            ANY,
            [
                (88, 15, Decimal('2000000.00'), Decimal('0.00')),
                (88, 14, Decimal('0.00'), Decimal('2000000.00')),
            ]
        )
        self.assertTrue(any(
            call.args[1][-1] == 'hutang'
            for call in cursor.execute.call_args_list
            if 'INSERT INTO umkm_journals' in call.args[0]
        ))
        connection.commit.assert_called_once()

    @patch('app.accounting.get_db_connection')
    def test_supplier_payment_reduces_payables_and_credits_cash(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 14},
            {'id': 1, 'account_code': '11001', 'account_type': 'aset', 'normal_balance': 'debit'},
            {'id': 22},
        ]
        cursor.fetchall.return_value = [
            {'transaction_type': 'invoice', 'amount': Decimal('5000.00')}
        ]
        cursor.lastrowid = 89
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        post_subledger_transaction(
            owner_id=7,
            party_type='supplier',
            transaction_type='payment',
            party_name='Supplier A',
            entry_date='2026-11-17',
            reference='PAY-1',
            description='Pembayaran sebagian',
            amount='2000',
            account_id='1',
            cash_flow_category='operasional',
        )

        cursor.executemany.assert_called_once_with(
            ANY,
            [
                (89, 14, Decimal('2000.00'), Decimal('0.00')),
                (89, 1, Decimal('0.00'), Decimal('2000.00')),
            ]
        )
        connection.commit.assert_called_once()

    @patch('app.accounting.get_db_connection')
    def test_payment_cannot_exceed_party_balance(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 3},
            {'id': 1, 'account_code': '11001', 'account_type': 'aset', 'normal_balance': 'debit'},
            {'id': 12},
        ]
        cursor.fetchall.return_value = [
            {'transaction_type': 'invoice', 'amount': Decimal('500.00')}
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.assertRaisesRegex(ValueError, 'melebihi saldo'):
            post_subledger_transaction(
                owner_id=7,
                party_type='customer',
                transaction_type='payment',
                party_name='Toko A',
                entry_date='2026-11-17',
                reference=None,
                description='Pembayaran',
                amount='501',
                account_id='1',
                cash_flow_category='operasional',
            )

        self.assertFalse(any(
            'INSERT INTO umkm_journals' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    @patch('app.accounting.get_db_connection')
    def test_customer_payment_debits_cash_and_reduces_receivables(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {'id': 3},
            {'id': 1, 'account_code': '11001', 'account_type': 'aset', 'normal_balance': 'debit'},
            {'id': 12},
        ]
        cursor.fetchall.return_value = [
            {'transaction_type': 'invoice', 'amount': Decimal('1000.00')}
        ]
        cursor.lastrowid = 90
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        post_subledger_transaction(
            owner_id=7,
            party_type='customer',
            transaction_type='payment',
            party_name='Toko A',
            entry_date='2026-11-17',
            reference='PAY-1',
            description='Pembayaran sebagian',
            amount='300',
            account_id='1',
            cash_flow_category='operasional',
        )

        cursor.executemany.assert_called_once_with(
            ANY,
            [
                (90, 1, Decimal('300.00'), Decimal('0.00')),
                (90, 3, Decimal('0.00'), Decimal('300.00')),
            ]
        )
        connection.commit.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_subledger_data', return_value={
        'parties': [], 'entries': [], 'total_balance': Decimal('0.00')
    })
    @patch('app.routes.get_accounts', return_value=[
        {'id': 1, 'account_code': '11003', 'account_name': 'Piutang Usaha', 'account_type': 'aset', 'normal_balance': 'debit'},
        {'id': 2, 'account_code': '41001', 'account_name': 'Penjualan', 'account_type': 'pendapatan', 'normal_balance': 'kredit'},
        {'id': 3, 'account_code': '11001', 'account_name': 'Kas', 'account_type': 'aset', 'normal_balance': 'debit'},
        {'id': 4, 'account_code': '21001', 'account_name': 'Utang Dagang', 'account_type': 'kewajiban', 'normal_balance': 'kredit'},
    ])
    def test_receivable_menu_renders_party_and_transaction_form(
        self, _get_accounts, _get_subledger_data, _umkm_access_is_valid
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/piutang')
            payable_response = client.get('/umkm/hutang')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Piutang', response.data)
        self.assertIn(b'pelanggan', response.data)
        self.assertIn(b'Simpan Transaksi', response.data)
        self.assertIn(b'Cetak Piutang', response.data)
        self.assertEqual(payable_response.status_code, 200)
        self.assertIn(b'Hutang', payable_response.data)
        self.assertIn(b'pemasok', payable_response.data)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_journal_lines', return_value=[])
    @patch('app.routes.get_accounts', return_value=[
        {'id': 1, 'account_code': '11003', 'account_name': 'Piutang Usaha', 'account_type': 'aset', 'normal_balance': 'debit'},
        {'id': 2, 'account_code': '41001', 'account_name': 'Penjualan', 'account_type': 'pendapatan', 'normal_balance': 'kredit'},
    ])
    @patch('app.routes.get_db_connection')
    def test_manual_journal_cannot_post_to_control_accounts(
        self, get_db_connection, _get_accounts, _get_journal_lines,
        _umkm_access_is_valid
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/jurnal', data={
                'journal_date': '2026-11-17',
                'description': 'Jurnal manual',
                'journal_type': 'umum',
                'cash_flow_category': 'operasional',
                'account_id': ['1', '2'],
                'debit': ['100', ''],
                'credit': ['', '100'],
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'menu Piutang atau Hutang', response.data)
        self.assertNotIn(b'11003 - Piutang Usaha', response.data)
        get_db_connection.assert_not_called()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_accounts', return_value=[
        {'id': 1, 'account_code': '11001', 'account_name': 'Kas', 'account_type': 'aset', 'normal_balance': 'debit'},
        {'id': 2, 'account_code': '41001', 'account_name': 'Penjualan', 'account_type': 'pendapatan', 'normal_balance': 'kredit'},
    ])
    @patch('app.routes.get_db_connection')
    def test_subledger_journal_cannot_be_edited_from_general_journal(
        self, get_db_connection, _get_accounts, _umkm_access_is_valid
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'id': 9, 'source_type': 'piutang'}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/jurnal', data={
                'journal_id': '9',
                'journal_date': '2026-11-17',
                'description': 'Ubah jurnal pembantu',
                'journal_type': 'umum',
                'cash_flow_category': 'operasional',
                'account_id': ['1', '2'],
                'debit': ['100', ''],
                'credit': ['', '100'],
            })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(any(
            'UPDATE umkm_journals' in call.args[0]
            or 'DELETE FROM umkm_journal_lines' in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.rollback.assert_called_once()

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.accounting.get_journal_lines', return_value=[
        {
            'journal_id': 3, 'journal_date': '2026-11-17', 'reference': 'INV-1',
            'description': 'Piutang Toko A', 'journal_type': 'umum',
            'cash_flow_category': 'nonkas', 'account_id': 1,
            'account_code': '11003', 'account_name': 'Piutang Usaha',
            'account_type': 'aset', 'normal_balance': 'debit',
            'debit': Decimal('10000000'), 'credit': Decimal('0'),
        },
        {
            'journal_id': 3, 'journal_date': '2026-11-17', 'reference': 'INV-1',
            'description': 'Piutang Toko A', 'journal_type': 'umum',
            'cash_flow_category': 'nonkas', 'account_id': 2,
            'account_code': '41001', 'account_name': 'Penjualan',
            'account_type': 'pendapatan', 'normal_balance': 'kredit',
            'debit': Decimal('0'), 'credit': Decimal('10000000'),
        },
        {
            'journal_id': 4, 'journal_date': '2026-11-17', 'reference': 'BILL-1',
            'description': 'Hutang Supplier A', 'journal_type': 'umum',
            'cash_flow_category': 'nonkas', 'account_id': 3,
            'account_code': '51001', 'account_name': 'Pembelian Barang Dagangan',
            'account_type': 'beban', 'normal_balance': 'debit',
            'debit': Decimal('7000000'), 'credit': Decimal('0'),
        },
        {
            'journal_id': 4, 'journal_date': '2026-11-17', 'reference': 'BILL-1',
            'description': 'Hutang Supplier A', 'journal_type': 'umum',
            'cash_flow_category': 'nonkas', 'account_id': 4,
            'account_code': '21001', 'account_name': 'Utang Dagang',
            'account_type': 'kewajiban', 'normal_balance': 'kredit',
            'debit': Decimal('0'), 'credit': Decimal('7000000'),
        },
    ])
    def test_receivable_journal_is_in_balance_sheet_and_reports_have_formal_exports(
        self, _get_journal_lines, _umkm_access_is_valid
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/laporan?start_date=2026-11-01&end_date=2026-11-30')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Piutang Usaha', response.data)
        self.assertIn(b'Utang Dagang', response.data)
        self.assertIn(b'10000000', response.data)
        self.assertIn(b'7000000', response.data)
        self.assertIn(b'formaction="/umkm/laporan/pdf"', response.data)
        self.assertIn(b'formaction="/umkm/laporan/excel"', response.data)
        self.assertNotIn(b'data-print-target="umkmPrintIncomeStatement"', response.data)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_journal_lines', return_value=[])
    @patch('app.routes.get_accounts', return_value=[
        {'id': 1, 'account_code': '11001', 'account_name': 'Kas', 'account_type': 'aset', 'normal_balance': 'debit'}
    ])
    def test_ledger_has_an_independent_print_action(
        self, _get_accounts, _get_journal_lines, _umkm_access_is_valid
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: str(value or 0), 'id_number')
        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/buku-besar')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-print-target="umkmLedgerPrint"', response.data)


if __name__ == '__main__':
    unittest.main()
