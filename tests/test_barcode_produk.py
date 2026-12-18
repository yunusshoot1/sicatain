import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from app.routes import main_bp


class BarcodeProdukEditTest(unittest.TestCase):
    def test_edit_button_has_matching_modal(self):
        app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates'),
        )
        app.secret_key = 'test-secret'

        @app.template_filter('id_number')
        def id_number(value):
            return str(value or 0)

        app.register_blueprint(main_bp)
        barcode = {
            'id': 73,
            'nama_barang': 'Kopi',
            'kode_barang': 'KOPI-1',
            'ean13': '1234567890123',
            'nama_kategori': 'Minuman',
            'kategori_id': 5,
            'harga_beli': 8000,
            'harga_jual': 10000,
            'stok': 5,
            'jumlah_label': 1,
            'deskripsi': '',
        }

        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 5, 'role': 'admin'})

            with patch('app.routes._admin_access_is_valid', return_value=True), \
                    patch('app.routes._role_has_permission', return_value=True), \
                    patch('app.routes._load_user_permissions', return_value={}), \
                    patch('app.routes.get_all_barcode_produk', return_value=[barcode]), \
                    patch('app.routes.get_all_kategori', return_value=[{
                        'id': 5,
                        'nama_kategori': 'Minuman',
                    }]):
                response = client.get('/barcode-produk')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('data-bs-target="#editModal73"', page)
        self.assertIn('id="editModal73"', page)


if __name__ == '__main__':
    unittest.main()
