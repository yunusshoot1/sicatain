import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import Mock, patch

from flask import Flask

from app.accounting import (
    _close_pos_day_with_cursor,
    _insert_auto_journal,
    get_pending_pos_days,
    post_cash_movement_journal,
    post_opening_balance_journal,
    post_pos_sale_reversal_journal,
    post_purchase_journal,
    post_sales_return_journal,
    post_supplier_return_journal,
)
from app.routes import main_bp


ACCOUNT_ROWS = [
    ('11001', 1),
    ('11002', 2),
    ('11008', 3),
    ('21001', 4),
    ('41001', 5),
    ('42002', 6),
    ('51015', 7),
    ('31001', 8),
    ('32001', 9),
    ('41002', 10),
    ('51013', 11),
    ('42001', 12),
]


class AccountingCursor:
    """Small scripted cursor for automatic journal functions."""

    def __init__(
        self, transactions=(), purchase_date=None, return_date=None,
        movement_date=None, duplicate_journal_id=None,
    ):
        self.transactions = list(transactions)
        self.purchase_date = purchase_date
        self.return_date = return_date
        self.movement_date = movement_date
        self.duplicate_journal_id = duplicate_journal_id
        self.executions = []
        self.bulk_executions = []
        self.lastrowid = 100
        self.rowcount = 1
        self._rows = []

    def execute(self, query, params=()):
        normalized = ' '.join(str(query).split())
        self.executions.append((normalized, params))
        self.lastrowid += 1
        self.rowcount = 1
        self._rows = []
        if 'AS book_owner_id' in normalized:
            self._rows = [(7,)]
        elif 'SELECT MAX(batch_no)' in normalized:
            self._rows = [(0,)]
        elif 'SELECT account_code, id FROM umkm_accounts' in normalized:
            self._rows = list(ACCOUNT_ROWS)
        elif 'FROM transaksi t' in normalized and 'DATE(t.created_at) = %s' in normalized:
            self._rows = list(self.transactions)
        elif 'SELECT id FROM umkm_journals' in normalized:
            if self.duplicate_journal_id is not None:
                self._rows = [(self.duplicate_journal_id,)]
        elif 'FROM purchases' in normalized and self.purchase_date is not None:
            self._rows = [(self.purchase_date,)]
        elif 'FROM supplier_returns' in normalized and self.return_date is not None:
            self._rows = [(self.return_date,)]
        elif 'FROM kas_shift_movements' in normalized and self.movement_date is not None:
            self._rows = [(self.movement_date,)]
        if 'INSERT IGNORE INTO umkm_journals' in normalized and self.duplicate_journal_id is not None:
            self.rowcount = 0

    def fetchall(self):
        return list(self._rows)

    def executemany(self, query, params):
        self.bulk_executions.append((' '.join(str(query).split()), list(params)))

    def journal_insert(self):
        return next(
            execution for execution in self.executions
            if 'INSERT IGNORE INTO umkm_journals' in execution[0]
        )

    def journal_lines(self):
        return next(
            params for query, params in self.bulk_executions
            if 'INSERT INTO umkm_journal_lines' in query
        )


class PosJournalAccountingTest(unittest.TestCase):
    def test_daily_closing_groups_sales_and_posts_balanced_journal(self):
        cursor = AccountingCursor(transactions=[
            {
                'id': 55, 'kode_transaksi': 'TRX-55', 'total': Decimal('90000'),
                'diskon_nominal': Decimal('10000'), 'metode_pembayaran': 'tunai',
                'cost_total': Decimal('60000'),
            },
            {
                'id': 56, 'kode_transaksi': 'TRX-56', 'total': Decimal('50000'),
                'diskon_nominal': Decimal('0'), 'metode_pembayaran': 'transfer',
                'cost_total': Decimal('30000'),
            },
        ])

        result = _close_pos_day_with_cursor(cursor, 7, '2026-12-15', closed_by=3)

        self.assertTrue(result['closed'])
        self.assertEqual(result['transaction_count'], 2)
        self.assertEqual(result['gross_total'], Decimal('150000.00'))
        self.assertEqual(result['discount_total'], Decimal('10000.00'))
        self.assertEqual(result['net_total'], Decimal('140000.00'))
        self.assertEqual(result['cost_total'], Decimal('90000.00'))

        _journal_query, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[0], 7)
        self.assertEqual(journal_params[1], date(2026, 12, 15))
        self.assertEqual(journal_params[2], 'POS-20261215-B1')
        self.assertEqual(journal_params[4], 'umum')
        self.assertEqual(journal_params[5], 'operasional')
        self.assertEqual(journal_params[6], 'kasir_harian')
        self.assertEqual(journal_params[7], result['closing_id'])

        lines = cursor.journal_lines()
        self.assertEqual(
            lines,
            [
                (result['journal_id'], 1, Decimal('90000.00'), Decimal('0.00')),
                (result['journal_id'], 2, Decimal('50000.00'), Decimal('0.00')),
                (result['journal_id'], 6, Decimal('10000.00'), Decimal('0.00')),
                (result['journal_id'], 5, Decimal('0.00'), Decimal('150000.00')),
                (result['journal_id'], 7, Decimal('90000.00'), Decimal('0.00')),
                (result['journal_id'], 3, Decimal('0.00'), Decimal('90000.00')),
            ]
        )
        self.assertEqual(
            sum(line[2] for line in lines),
            sum(line[3] for line in lines),
        )

        link_executions = [
            execution for execution in cursor.executions
            if 'INSERT IGNORE INTO umkm_pos_journal_links' in execution[0]
        ]
        self.assertEqual(len(link_executions), 2)
        self.assertEqual(
            [execution[1][3] for execution in link_executions], [55, 56]
        )

    def test_daily_journal_insert_is_idempotent_when_source_exists(self):
        cursor = AccountingCursor(duplicate_journal_id=77)

        journal_id, created = _insert_auto_journal(
            cursor, 7, '2026-12-15', 'POS-20261215-B1',
            'Penjualan kasir harian 2026-12-15', 'umum', 'operasional',
            'kasir_harian', 12,
            [('11001', 100000, 0), ('41001', 0, 100000)],
            {'11001': 1, '41001': 5},
        )

        self.assertEqual(journal_id, 77)
        self.assertFalse(created)
        self.assertEqual(cursor.bulk_executions, [])

    def test_pending_days_use_the_linked_umkm_ledger_owner(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [(55,)],
            [{
                'closing_date': datetime(2026, 12, 15),
                'transaction_count': 2,
                'gross_total': Decimal('150000.00'),
                'discount_total': Decimal('10000.00'),
                'net_total': Decimal('140000.00'),
                'cost_total': Decimal('90000.00'),
            }],
        ]
        connection = Mock()
        connection.cursor.return_value = cursor

        with patch('app.accounting.get_db_connection', return_value=connection):
            days = get_pending_pos_days(8)

        self.assertEqual(days[0]['closing_date'], date(2026, 12, 15))
        self.assertEqual(days[0]['transaction_count'], 2)
        self.assertEqual(days[0]['net_total'], Decimal('140000.00'))
        grouped_query = next(
            call for call in cursor.execute.call_args_list
            if 'GROUP BY DATE(t.created_at)' in call.args[0]
        )
        self.assertEqual(grouped_query.args[1], (55, 55, 55))
        connection.close.assert_called_once()

    def test_purchase_with_supplier_credits_trade_payables(self):
        cursor = AccountingCursor(
            purchase_date=datetime(2026, 12, 15, 8, 30),
        )

        created = post_purchase_journal(
            cursor, 7, 12, '250000', supplier_id=4,
            payment_method='tunai', note='Nota supplier',
        )

        self.assertTrue(created)
        _, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[1], date(2026, 12, 15))
        self.assertEqual(journal_params[4], 'umum')
        self.assertEqual(journal_params[5], 'nonkas')
        self.assertEqual(journal_params[6], 'pembelian')
        self.assertEqual(journal_params[7], 12)
        self.assertEqual(
            cursor.journal_lines(),
            [
                (cursor.lastrowid, 3, Decimal('250000.00'), Decimal('0.00')),
                (cursor.lastrowid, 4, Decimal('0.00'), Decimal('250000.00')),
            ],
        )

    def test_purchase_without_supplier_uses_selected_bank_account(self):
        cursor = AccountingCursor(
            purchase_date=datetime(2026, 12, 15, 9, 0),
        )

        post_purchase_journal(
            cursor, 7, 13, '175000', supplier_id=None,
            payment_method='transfer',
        )

        _, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[5], 'operasional')
        lines = cursor.journal_lines()
        self.assertEqual(lines[0][2], Decimal('175000.00'))
        self.assertEqual(lines[1][1], 2)
        self.assertEqual(lines[1][3], Decimal('175000.00'))

    def test_supplier_return_reverses_inventory_and_payables(self):
        cursor = AccountingCursor(
            return_date=datetime(2026, 12, 15, 10, 0),
        )

        created = post_supplier_return_journal(
            cursor, 7, 21, '80000', supplier_id=4, note='Barang rusak',
        )

        self.assertTrue(created)
        _, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[5], 'nonkas')
        self.assertEqual(journal_params[6], 'retur_pembelian')
        self.assertEqual(
            cursor.journal_lines(),
            [
                (cursor.lastrowid, 4, Decimal('80000.00'), Decimal('0.00')),
                (cursor.lastrowid, 3, Decimal('0.00'), Decimal('80000.00')),
            ],
        )

    def test_sales_return_posts_refund_and_perpetual_inventory_reversal(self):
        cursor = AccountingCursor()

        created = post_sales_return_journal(
            cursor, 7, 42, 55, '30000', 'tunai', '12000',
            restocked=True, reason='Barang baik',
        )

        self.assertTrue(created)
        _, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[2], 'RETUR-PENJUALAN-42')
        self.assertEqual(journal_params[6], 'retur_penjualan')
        self.assertEqual(journal_params[7], 42)
        lines = cursor.journal_lines()
        self.assertEqual(
            [(line[1], line[2], line[3]) for line in lines],
            [
                (12, Decimal('30000.00'), Decimal('0.00')),
                (1, Decimal('0.00'), Decimal('30000.00')),
                (3, Decimal('12000.00'), Decimal('0.00')),
                (7, Decimal('0.00'), Decimal('12000.00')),
            ],
        )

    def test_damaged_sales_return_does_not_restore_inventory_or_reverse_cogs(self):
        cursor = AccountingCursor()

        post_sales_return_journal(
            cursor, 7, 43, 55, '30000', 'transfer', '12000',
            restocked=False, reason='Barang cacat',
        )

        self.assertEqual(
            [(line[1], line[2], line[3]) for line in cursor.journal_lines()],
            [
                (12, Decimal('30000.00'), Decimal('0.00')),
                (2, Decimal('0.00'), Decimal('30000.00')),
            ],
        )

    def test_opening_balance_uses_balance_sheet_accounts_and_one_time_source(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [],
            [
                {'id': 1, 'account_type': 'aset'},
                {'id': 8, 'account_type': 'ekuitas'},
            ],
            [
                {'id': 1, 'account_code': '11001'},
                {'id': 8, 'account_code': '31001'},
            ],
        ]
        cursor.rowcount = 1
        cursor.lastrowid = 77

        journal_id, created = post_opening_balance_journal(
            cursor, 7, date(2026, 12, 1), [
                {'account_id': 1, 'debit': '500000', 'credit': '0'},
                {'account_id': 8, 'debit': '0', 'credit': '500000'},
            ],
            'Saldo awal usaha bulan Desember',
        )

        self.assertEqual(journal_id, 77)
        self.assertTrue(created)
        insert = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT IGNORE INTO umkm_journals' in call.args[0]
        )
        self.assertEqual(insert.args[1][2:4], (
            'NERACA-AWAL', 'Saldo awal usaha bulan Desember'
        ))
        self.assertEqual(insert.args[1][4:8], (
            'saldo_awal', 'nonkas', 'saldo_awal', 7
        ))

    def test_opening_balance_rejects_income_statement_accounts(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [],
            [
                {'id': 1, 'account_type': 'pendapatan'},
                {'id': 8, 'account_type': 'ekuitas'},
            ],
        ]

        with self.assertRaisesRegex(ValueError, 'aset, kewajiban, dan ekuitas'):
            post_opening_balance_journal(
                cursor, 7, date(2026, 12, 1), [
                    {'account_id': 1, 'debit': '100', 'credit': '0'},
                    {'account_id': 8, 'debit': '0', 'credit': '100'},
                ],
            )

    def test_existing_opening_balance_prevents_duplicate_posting(self):
        cursor = Mock()
        cursor.fetchall.return_value = [{'id': 77}]

        journal_id, created = post_opening_balance_journal(
            cursor, 7, date(2026, 12, 1), [],
        )

        self.assertEqual(journal_id, 77)
        self.assertFalse(created)
        self.assertEqual(cursor.execute.call_count, 1)
        cursor.executemany.assert_not_called()

    def test_cash_movement_categories_map_to_ledger_accounts(self):
        for direction, category, debit_account, credit_account, flow in (
            ('in', 'modal', 1, 8, 'pendanaan'),
            ('out', 'supplier_payment', 4, 1, 'operasional'),
        ):
            with self.subTest(direction=direction, category=category):
                cursor = AccountingCursor(
                    movement_date=datetime(2026, 12, 15, 11, 0),
                )

                post_cash_movement_journal(
                    cursor, 7, 30, direction, '45000',
                    category=category, note='Uji kas',
                )

                _, journal_params = cursor.journal_insert()
                self.assertEqual(journal_params[5], flow)
                self.assertEqual(
                    journal_params[6],
                    'kas_masuk' if direction == 'in' else 'kas_keluar',
                )
                lines = cursor.journal_lines()
                self.assertEqual(
                    (lines[0][1], lines[0][2]), (debit_account, Decimal('45000.00'))
                )
                self.assertEqual(
                    (lines[1][1], lines[1][3]), (credit_account, Decimal('45000.00'))
                )

    def test_cancelled_sale_uses_original_journal_owner(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [{'owner_id': 91}],
            list(ACCOUNT_ROWS),
        ]
        cursor.rowcount = 1
        cursor.lastrowid = 300

        created = post_pos_sale_reversal_journal(
            cursor, 7, 55, transaction_code='TRX-55',
            total='90000', discount_nominal='10000',
            payment_method='tunai', cost_of_goods='60000',
        )

        self.assertTrue(created)
        journal_call = next(
            call for call in cursor.execute.call_args_list
            if 'INSERT IGNORE INTO umkm_journals' in call.args[0]
        )
        self.assertEqual(journal_call.args[1][0], 91)

    def test_cancelled_sale_posts_reversal_journal(self):
        cursor = AccountingCursor()

        created = post_pos_sale_reversal_journal(
            cursor, 7, 55, transaction_code='TRX-55',
            total='90000', discount_nominal='10000',
            payment_method='tunai', cost_of_goods='60000',
        )

        self.assertTrue(created)
        _, journal_params = cursor.journal_insert()
        self.assertEqual(journal_params[2], 'BATAL-TRX-55')
        self.assertEqual(journal_params[4], 'penyesuaian')
        self.assertEqual(journal_params[6], 'kasir_penyesuaian')
        self.assertEqual(journal_params[7], 55)
        lines = cursor.journal_lines()
        self.assertEqual(
            lines,
            [
                (cursor.lastrowid, 5, Decimal('100000.00'), Decimal('0.00')),
                (cursor.lastrowid, 1, Decimal('0.00'), Decimal('90000.00')),
                (cursor.lastrowid, 6, Decimal('0.00'), Decimal('10000.00')),
                (cursor.lastrowid, 3, Decimal('60000.00'), Decimal('0.00')),
                (cursor.lastrowid, 7, Decimal('0.00'), Decimal('60000.00')),
            ],
        )


class PosJournalRouteTest(unittest.TestCase):
    def _app(self):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.add_template_filter(lambda value: f'{float(value or 0):,.0f}', 'id_number')
        app.register_blueprint(main_bp)
        return app

    def test_close_day_route_requires_csrf_token(self):
        app = self._app()
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.post('/umkm/penutupan-harian', data={
                'closing_date': '2026-12-15',
            })

        self.assertEqual(response.status_code, 400)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.close_pos_day')
    def test_close_day_route_creates_daily_journal(
        self, close_pos_day, _umkm_access_is_valid
    ):
        close_pos_day.return_value = {
            'closed': True,
            'journal_id': 90,
            'closing_date': '2026-12-15',
            'transaction_count': 2,
            'net_total': Decimal('140000.00'),
        }
        app = self._app()
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 7, 'role': 'umkm',
                    '_csrf_token': 'token-sah',
                })
            response = client.post('/umkm/penutupan-harian', data={
                'csrf_token': 'token-sah',
                'closing_date': '2026-12-15',
            })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/umkm/jurnal'))
        close_pos_day.assert_called_once_with(
            7, '2026-12-15', closed_by=7
        )

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.get_pos_journal_detail')
    @patch('app.routes.get_pos_day_summary')
    @patch('app.routes.get_pending_pos_days', return_value=[])
    @patch('app.routes.sync_auto_pos_closings', return_value=[])
    @patch('app.routes.get_journal_lines', return_value=[])
    @patch('app.routes.get_accounts')
    def test_detail_journal_route_shows_linked_transactions(
        self, get_accounts, _get_journal_lines, _sync, _pending,
        _summary, get_detail, _umkm_access_is_valid
    ):
        get_accounts.return_value = [{
            'id': 1, 'account_code': '11001', 'account_name': 'Kas',
            'account_type': 'aset', 'normal_balance': 'debit',
        }]
        _summary.return_value = {
            'closing_date': '2026-12-15', 'pending': {}, 'totals': {},
            'closings': [],
        }
        get_detail.return_value = {
            'journal': {
                'id': 90, 'journal_date': date(2026, 12, 15),
                'reference': 'POS-20261215-B1',
                'description': 'Penjualan kasir harian 2026-12-15',
                'journal_type': 'umum', 'cash_flow_category': 'operasional',
                'source_type': 'kasir_harian', 'source_id': 3,
            },
            'closing': {
                'batch_no': 1, 'transaction_count': 1,
                'net_total': Decimal('90000'), 'cost_total': Decimal('60000'),
            },
            'transactions': [{
                'transaction_id': 55, 'kode_transaksi': 'TRX-55',
                'created_at': datetime(2026, 12, 15, 8, 30),
                'nama_kasir': 'Kasir Aktif', 'payment_method': 'tunai',
                'gross_amount': Decimal('100000'),
                'discount_amount': Decimal('10000'),
                'net_amount': Decimal('90000'),
                'cost_amount': Decimal('60000'), 'status': 'selesai',
            }],
        }
        app = self._app()
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 7, 'role': 'umkm'})
            response = client.get('/umkm/jurnal?detail_journal=90')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Detail Jurnal Kasir', response.data)
        self.assertIn(b'TRX-55', response.data)
        self.assertIn(b'Kasir Aktif', response.data)
        get_detail.assert_called_once_with(7, '90')

    @patch('app.accounting.post_pos_sale_reversal_journal')
    @patch('app.routes.record_stock_mutation')
    @patch('app.routes.get_db_connection')
    @patch('app.routes.get_account_owner_id', return_value=8)
    @patch('app.routes._role_has_permission', return_value=True)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_cancel_route_restores_stock_and_posts_reversal(
        self, _admin_access, _permission, _owner_id, get_db_connection,
        record_stock_mutation, reversal
    ):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            {
                'id': 55, 'kode_transaksi': 'TRX-55',
                'total': Decimal('90000'), 'diskon_nominal': Decimal('10000'),
                'metode_pembayaran': 'tunai', 'status': 'selesai',
                'nama_kasir': 'Kasir Aktif',
            },
            {'id': 1},
            None,
        ]
        cursor.fetchall.return_value = [{
            'barang_id': 5, 'jumlah': 2, 'nama_barang': 'Kopi',
            'kode_barang': 'K-1', 'stok': 10,
        }]
        cursor.rowcount = 1
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection
        app = self._app()

        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 1, 'role': 'admin',
                    'nama_lengkap': 'Admin Toko',
                    '_csrf_token': 'token-sah',
                })
            response = client.post('/batalkan-transaksi', data={
                'csrf_token': 'token-sah',
                'kode_transaksi': 'TRX-55',
            })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/riwayat-transaksi'))
        reversal.assert_called_once()
        self.assertEqual(reversal.call_args.args[1], 8)
        self.assertEqual(reversal.call_args.args[2], 55)
        record_stock_mutation.assert_called_once()
        self.assertEqual(
            record_stock_mutation.call_args.args[5], 'sale_cancellation'
        )
        self.assertTrue(any(
            "UPDATE transaksi SET status = 'batal'" in call.args[0]
            for call in cursor.execute.call_args_list
        ))
        connection.commit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
