import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from flask import Flask
from openpyxl import load_workbook

from app.utils import (
    _report_period_range, export_to_excel, export_to_pdf, get_laporan_data,
)


class LaporanLabaRugiTest(unittest.TestCase):
    def test_period_range_supports_calendar_week_month_and_year(self):
        self.assertEqual(
            _report_period_range('mingguan', '2026-12-31'),
            ('2026-12-28', '2027-01-03')
        )
        self.assertEqual(
            _report_period_range('bulanan', '2024-02-29'),
            ('2024-02-01', '2024-02-29')
        )
        self.assertEqual(
            _report_period_range('tahunan', '2024-02-29'),
            ('2024-01-01', '2024-12-31')
        )

    @patch('app.utils.get_db_connection')
    def test_report_subtracts_operating_cost_and_preserves_a_net_loss(
        self, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchall.side_effect = [
            [{'id': 8, 'total': 100000, 'diskon_nominal': 2500}],
            [{'transaksi_id': 8, 'total_modal': 80000}],
        ]
        cursor.fetchone.side_effect = [
            {'count': 1, 'total': 100000},
            {'total': 30000},
            {'total': 2},
        ]
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        report = get_laporan_data('harian', '2026-12-13', user_id=7)

        self.assertEqual(report['total_pendapatan'], 100000)
        self.assertEqual(report['total_diskon'], 2500)
        self.assertEqual(report['total_modal'], 80000)
        self.assertEqual(report['biaya_operasional'], 30000)
        self.assertEqual(report['total_pengeluaran'], 110000)
        self.assertEqual(report['laba_bersih'], -10000)
        self.assertEqual(report['total_kerugian'], 10000)
        expense_query = cursor.execute.call_args_list[2]
        self.assertIn("m.category = 'kas_out'", expense_query.args[0])
        self.assertEqual(expense_query.args[1], (
            '2026-12-13', '2026-12-13', 7, 7, 7
        ))
        connection.close.assert_called_once()

    @patch('app.utils.get_laporan_data')
    def test_excel_export_includes_profit_loss_breakdown(self, get_report):
        get_report.return_value = {
            'total_transaksi': 1,
            'total_pendapatan': 100000,
            'total_diskon': 5000,
            'total_items': 2,
            'total_keuntungan': 20000,
            'total_modal': 80000,
            'biaya_operasional': 30000,
            'total_pengeluaran': 110000,
            'laba_bersih': -10000,
            'transaksi': [],
            'periode_mulai': '2026-12-13',
            'periode_selesai': '2026-12-13',
        }
        app = Flask(__name__)
        with app.app_context():
            response = export_to_excel('harian', '2026-12-13', user_id=7)

        workbook = load_workbook(BytesIO(response.get_data()))
        sheet = workbook['Laporan']
        self.assertEqual(sheet['A10'].value, 'RINCIAN LABA RUGI')
        self.assertEqual(sheet['G12'].value, 100000)
        self.assertEqual(sheet['A13'].value, 'Diskon (sudah diperhitungkan)')
        self.assertEqual(sheet['G13'].value, 5000)
        self.assertEqual(sheet['A17'].value, 'Rugi bersih')
        self.assertEqual(sheet['G17'].value, -10000)
        self.assertEqual(sheet['A18'].value, 'DETAIL TRANSAKSI')
        self.assertIn('Periode: 2026-12-13 - 2026-12-13', sheet['A2'].value)

    @patch('app.utils.get_laporan_data')
    def test_pdf_export_generates_profit_loss_report(self, get_report):
        get_report.return_value = {
            'total_transaksi': 0,
            'total_pendapatan': 0,
            'total_diskon': 0,
            'total_items': 0,
            'total_keuntungan': 0,
            'total_modal': 0,
            'biaya_operasional': 0,
            'total_pengeluaran': 0,
            'laba_bersih': 0,
            'total_kerugian': 0,
            'transaksi': [],
            'periode_mulai': '2026-12-13',
            'periode_selesai': '2026-12-13',
        }
        app = Flask(__name__)
        with app.app_context():
            response = export_to_pdf('harian', '2026-12-13', user_id=7)

        self.assertEqual(response.mimetype, 'application/pdf')
        self.assertTrue(response.get_data().startswith(b'%PDF-'))
        self.assertIn('laporan_harian_2026-12-13.pdf', response.headers['Content-Disposition'])


if __name__ == '__main__':
    unittest.main()
