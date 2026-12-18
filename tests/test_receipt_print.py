import unittest
from unittest.mock import patch

from flask import Flask, render_template

from app.routes import main_bp


class ReceiptPrintTest(unittest.TestCase):
    @patch('app.routes._load_user_permissions', return_value={})
    def test_receipt_print_is_compact_and_keeps_item_payment_details(
        self, load_user_permissions
    ):
        app = Flask(__name__, template_folder='../templates')
        app.secret_key = 'test-secret'
        app.register_blueprint(main_bp)
        app.jinja_env.filters['id_number'] = lambda value: f'{value:,.0f}'.replace(',', '.')

        with app.test_request_context('/cetak-struk/AB12CD34EF'):
            response = render_template(
                'struk.html',
                settings={
                    'nama_toko': 'Toko Contoh',
                    'logo': 'logo.png',
                    'alamat': 'Jl. Contoh',
                    'telepon': '08123456789',
                    'footer_message': 'Terima kasih',
                },
                transaction={
                    'kode_transaksi': 'AB12CD34EF',
                    'tanggal': '14-12-2026 10:00',
                    'nama_kasir': 'Kasir',
                    'nama_pelanggan': 'Pelanggan',
                    'metode_pembayaran': 'Tunai',
                    'detail': [{
                        'nama_barang': 'Kopi',
                        'jumlah': 2,
                        'harga': 2500,
                        'subtotal': 4500,
                        'diskon_tipe': 'nominal',
                        'diskon_nilai': 250,
                        'diskon_nominal': 500,
                        'diskon_sumber': 'manual',
                    }],
                    'subtotal_kotor': 5000,
                    'total': 4500,
                    'diskon_produk_nominal': 500,
                    'diskon_lama_nominal': 0,
                    'diskon_nominal': 500,
                    'diskon_persen': 0,
                    'jumlah_bayar': 10000,
                    'kembalian': 5000,
                },
            )

        self.assertIn('<span class="receipt-item-qty">2</span>', response)
        self.assertIn('<span class="receipt-item-unit-price">2.500</span>', response)
        self.assertIn('<span class="receipt-item-total">4.500</span>', response)
        self.assertIn('Diskon produk (Rp 250/unit): -Rp 500', response)
        self.assertIn('>Diskon Produk</span><span>-Rp 500', response)
        self.assertIn('receipt-item-main', response)
        self.assertIn('<span>Produk</span>', response)
        self.assertIn('<span class="text-end">Qty</span>', response)
        self.assertIn('<span class="text-end">Harga</span>', response)
        self.assertIn('<span class="text-end">Subtotal</span>', response)
        self.assertIn('Tanggal/Jam', response)
        self.assertIn('Pembayaran', response)
        self.assertIn('Uang diterima', response)
        self.assertIn('Kembalian', response)
        self.assertLess(response.index('Toko Contoh'), response.index('Jl. Contoh'))
        self.assertIn('border-top: 1px dashed #000', response)
        self.assertLess(
            response.index('class="receipt-brand"'),
            response.index('class="receipt-store-name"'),
        )
        self.assertIn('@page { margin: 0; size: 58mm auto; }', response)
        print_styles = response.split('@media print', 1)[1].split(
            '</style>', 1
        )[0]
        self.assertNotRegex(print_styles, r'(?<![-\w])height\s*:')
        self.assertIn('padding: 4mm 3mm', print_styles)
        load_user_permissions.assert_called_once_with(None, None)


if __name__ == '__main__':
    unittest.main()
