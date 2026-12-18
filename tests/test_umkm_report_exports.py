import unittest
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from flask import Flask, Response
from openpyxl import load_workbook

from app.accounting import get_financial_reports
from app.routes import main_bp
from app.umkm_exports import export_umkm_report_excel, export_umkm_report_pdf


D = Decimal

REPORT_FIXTURE = {
    'trial_balance': [
        {
            'account_code': '11001', 'account_name': 'Kas',
            'trial_debit': D('1500000'), 'trial_credit': D('0'),
            'balance': D('1500000'), 'normal_balance': 'debit',
        },
        {
            'account_code': '31001', 'account_name': 'Modal Sendiri',
            'trial_debit': D('0'), 'trial_credit': D('1500000'),
            'balance': D('1500000'), 'normal_balance': 'kredit',
        },
    ],
    'trial_debit': D('1500000'),
    'trial_credit': D('1500000'),
    'income': D('2000000'),
    'expenses': D('500000'),
    'profit': D('1500000'),
    'income_details': [
        {'account_code': '41001', 'account_name': 'Penjualan', 'balance': D('2000000')},
    ],
    'expense_details': [
        {'account_code': '51011', 'account_name': 'Beban Gaji dan Administrasi', 'balance': D('500000')},
    ],
    'assets': [
        {'account_code': '11001', 'account_name': 'Kas', 'balance': D('1500000')},
    ],
    'liabilities': [],
    'equity': [
        {'account_code': '31001', 'account_name': 'Modal Sendiri', 'balance': D('1500000')},
    ],
    'retained_earnings': D('0'),
    'cash_flow': {
        'operasional': D('1500000'),
        'investasi': D('0'),
        'pendanaan': D('0'),
    },
    'cash_flow_opening_balance': D('1250000'),
    'cash_flow_ending_balance': D('2750000'),
    'cash_flow_total': D('1500000'),
    'asset_total': D('1500000'),
    'liability_total': D('0'),
    'equity_total': D('1500000'),
    'total_equity': D('1500000'),
    'equity_changes': {
        'beginning': D('0'),
        'profit': D('1500000'),
        'other_changes': D('0'),
        'ending': D('1500000'),
    },
    'ratios': [
        ('Rasio lancar', None, 'kali'),
        ('Rasio utang terhadap aset', D('0'), '%'),
    ],
}

STORE_FIXTURE = {
    'nama_toko': 'Toko Berkah Jaya',
    'alamat': 'Jl. Merdeka No. 12',
    'telepon': '0812-3456-7890',
    'email': 'halo@berkahjaya.id',
}


class UmkmReportExportTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = 'test-secret'

    @patch('app.accounting.get_journal_lines')
    def test_cash_flow_uses_opening_balance_without_counting_it_as_movement(
        self, get_journal_lines
    ):
        get_journal_lines.return_value = [
            {
                'journal_date': '2025-09-21', 'journal_type': 'saldo_awal',
                'cash_flow_category': 'nonkas', 'account_id': 1,
                'account_code': '11001', 'account_name': 'Kas',
                'account_type': 'aset', 'normal_balance': 'debit',
                'debit': D('125000000'), 'credit': D('0'),
            },
            {
                'journal_date': '2025-09-21', 'journal_type': 'saldo_awal',
                'cash_flow_category': 'nonkas', 'account_id': 2,
                'account_code': '31002', 'account_name': 'Penyertaan Modal',
                'account_type': 'ekuitas', 'normal_balance': 'kredit',
                'debit': D('0'), 'credit': D('125000000'),
            },
            {
                'journal_date': '2025-10-01', 'journal_type': 'umum',
                'cash_flow_category': 'operasional', 'account_id': 1,
                'account_code': '11001', 'account_name': 'Kas',
                'account_type': 'aset', 'normal_balance': 'debit',
                'debit': D('5000000'), 'credit': D('0'),
            },
            {
                'journal_date': '2025-10-01', 'journal_type': 'umum',
                'cash_flow_category': 'operasional', 'account_id': 3,
                'account_code': '41001', 'account_name': 'Penjualan',
                'account_type': 'pendapatan', 'normal_balance': 'kredit',
                'debit': D('0'), 'credit': D('5000000'),
            },
        ]

        reports = get_financial_reports(7, '2025-09-21', '2025-12-31')

        self.assertEqual(reports['cash_flow_opening_balance'], D('125000000'))
        self.assertEqual(reports['cash_flow']['pendanaan'], D('0'))
        self.assertEqual(reports['cash_flow']['operasional'], D('5000000'))
        self.assertEqual(reports['cash_flow_total'], D('5000000'))
        self.assertEqual(reports['cash_flow_ending_balance'], D('130000000'))

    @patch('app.umkm_exports.get_store_settings', return_value=STORE_FIXTURE)
    @patch('app.umkm_exports.get_financial_reports', return_value=REPORT_FIXTURE)
    def test_pdf_export_is_a_formal_pdf_document(self, _get_reports, _get_settings):
        with self.app.app_context():
            response = export_umkm_report_pdf(
                7, '2026-11-01', '2026-11-30', prepared_by='Budi Santoso'
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/pdf')
        self.assertTrue(response.get_data().startswith(b'%PDF'))
        self.assertIn('attachment;', response.headers['Content-Disposition'])
        self.assertIn('laporan_keuangan_2026-11-01_2026-11-30.pdf',
                      response.headers['Content-Disposition'])

    @patch('app.umkm_exports.get_store_settings', return_value=STORE_FIXTURE)
    @patch('app.umkm_exports.get_financial_reports', return_value=REPORT_FIXTURE)
    def test_excel_export_has_one_worksheet_per_report(self, _get_reports, _get_settings):
        with self.app.app_context():
            response = export_umkm_report_excel(
                7, '2026-11-01', '2026-11-30', prepared_by='Budi Santoso'
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.mimetype,
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertTrue(response.get_data().startswith(b'PK'))
        workbook = load_workbook(BytesIO(response.get_data()))
        self.assertEqual(
            workbook.sheetnames,
            ['Ringkasan', 'Neraca Saldo', 'Laba Rugi', 'Perubahan Modal',
             'Arus Kas', 'Rasio Keuangan', 'Posisi Keuangan'],
        )
        summary = workbook['Ringkasan']
        self.assertEqual(summary['A1'].value, 'Toko Berkah Jaya')
        self.assertEqual(summary['A3'].value, 'RINGKASAN LAPORAN KEUANGAN')
        self.assertEqual(summary['A7'].value, 2000000)
        trial_balance = workbook['Neraca Saldo']
        self.assertEqual(trial_balance['A7'].value, '11001')
        self.assertEqual(trial_balance['C7'].value, 1500000)
        self.assertEqual(trial_balance['F7'].value, 'D')
        self.assertEqual(trial_balance['F8'].value, 'K')
        cash_flow = workbook['Arus Kas']
        self.assertEqual(cash_flow['A7'].value, 'Saldo kas awal periode')
        self.assertEqual(cash_flow['B7'].value, 1250000)
        self.assertEqual(cash_flow['A11'].value, 'Kenaikan / (Penurunan) kas bersih')
        self.assertEqual(cash_flow['B11'].value, 1500000)
        self.assertEqual(cash_flow['A12'].value, 'Saldo kas akhir periode')
        self.assertEqual(cash_flow['B12'].value, 2750000)

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.export_umkm_report_pdf')
    def test_pdf_route_uses_selected_period_and_preparer(self, export_pdf, _umkm_access):
        export_pdf.return_value = Response(b'%PDF', status=200, mimetype='application/pdf')
        self.app.register_blueprint(main_bp)
        with self.app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 7,
                    'role': 'umkm',
                    'nama_lengkap': 'Budi Santoso',
                })
            response = client.get(
                '/umkm/laporan/pdf?start_date=2026-11-01&end_date=2026-11-30'
            )

        self.assertEqual(response.status_code, 200)
        export_pdf.assert_called_once_with(
            7, '2026-11-01', '2026-11-30', prepared_by='Budi Santoso'
        )

    @patch('app.routes._umkm_access_is_valid', return_value=True)
    @patch('app.routes.export_umkm_report_excel')
    def test_excel_route_uses_selected_period_and_preparer(self, export_excel, _umkm_access):
        export_excel.return_value = Response(b'PK', status=200)
        self.app.register_blueprint(main_bp)
        with self.app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({
                    'user_id': 7,
                    'role': 'umkm',
                    'nama_lengkap': 'Budi Santoso',
                })
            response = client.get(
                '/umkm/laporan/excel?start_date=2026-11-01&end_date=2026-11-30'
            )

        self.assertEqual(response.status_code, 200)
        export_excel.assert_called_once_with(
            7, '2026-11-01', '2026-11-30', prepared_by='Budi Santoso'
        )


if __name__ == '__main__':
    unittest.main()
