import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask, session

from app.routes import main_bp, scan_barcode, transaksi


class ScannerRouteTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = 'test-secret'

    def _call_scan_barcode(self, cart=None):
        with self.app.test_request_context(
            '/scan-barcode',
            method='POST',
            json={'barcode': '1234567890123'}
        ):
            session['user_id'] = 5
            if cart is not None:
                session['cart'] = cart
            response = scan_barcode()
            if isinstance(response, tuple):
                response = response[0]
            return response.get_json()

    @patch('app.routes.get_db_connection')
    def test_scan_rejects_empty_barcode(self, get_db_connection):
        with self.app.test_request_context('/scan-barcode', method='POST', json={'barcode': '  '}):
            session['user_id'] = 5
            response, status = scan_barcode()

        self.assertEqual(status, 400)
        self.assertEqual(response.get_json(), {
            'success': False,
            'message': 'Barcode tidak boleh kosong.'
        })
        get_db_connection.assert_not_called()

    @patch('app.routes.get_db_connection')
    @patch('app.routes._role_has_permission', return_value=False)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_admin_cannot_scan_with_disabled_mode(
        self, _access_is_valid, has_permission, get_db_connection
    ):
        with self.app.test_request_context(
            '/scan-barcode',
            method='POST',
            json={'barcode': '1234567890123', 'mode': 'camera'}
        ):
            session.update({'user_id': 17, 'role': 'admin'})
            response, status = scan_barcode()

        self.assertEqual(status, 403)
        self.assertEqual(response.get_json(), {
            'success': False,
            'message': 'Mode scanner ini dinonaktifkan untuk akun Anda.',
        })
        has_permission.assert_called_once_with(
            'admin', 'feature.scanner_camera', 17
        )
        get_db_connection.assert_not_called()

    def test_scan_rejects_invalid_modes(self):
        for mode in ('unknown', [], {}):
            with self.subTest(mode=mode):
                with self.app.test_request_context(
                    '/scan-barcode',
                    method='POST',
                    json={'barcode': '1234567890123', 'mode': mode}
                ):
                    session['user_id'] = 5
                    response, status = scan_barcode()

                self.assertEqual(status, 400)
                self.assertEqual(response.get_json(), {
                    'success': False,
                    'message': 'Mode scanner tidak valid.',
                })

    @patch('app.routes.get_db_connection')
    def test_scan_adds_product_to_cart(self, get_db_connection):
        product = {
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': Decimal('25.50'),
            'stok': 10
        }
        cursor = Mock()
        cursor.fetchone.return_value = product
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = self._call_scan_barcode()

        self.assertTrue(result['success'])
        self.assertEqual(result['cart'], [{
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': 25.5,
            'jumlah': 1,
            'subtotal': 25.5,
            'stok': 10,
            'diskon_tipe': 'none',
            'diskon_nilai': 0.0,
            'diskon_sumber': 'none',
            'diskon_per_unit': 0.0,
            'diskon_nominal': 0.0,
            'harga_setelah_diskon': 25.5,
            'subtotal_kotor': 25.5,
        }])
        self.assertEqual(
            cursor.execute.call_args.args[1],
            ('1234567890123', '1234567890123', 5)
        )
        query = ' '.join(cursor.execute.call_args.args[0].split())
        self.assertIn('FROM users u', query)
        self.assertIn("WHEN u.role = 'admin' THEN u.id", query)
        self.assertIn('b.user_id = (', query)
        connection.close.assert_called_once()

    @patch('app.routes.get_db_connection')
    def test_scan_increments_matching_cart_item(self, get_db_connection):
        product = {
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': Decimal('25.50'),
            'stok': 10
        }
        cursor = Mock()
        cursor.fetchone.return_value = product
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = self._call_scan_barcode([{
            'id': '7',
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': 25.5,
            'jumlah': 2,
            'subtotal': 51.0,
            'stok': 10
        }])

        self.assertTrue(result['success'])
        self.assertEqual(result['cart'][0]['jumlah'], 3)
        self.assertEqual(result['cart'][0]['subtotal'], 76.5)
        self.assertEqual(result['cart'][0]['subtotal_kotor'], 76.5)

    @patch('app.routes.get_db_connection')
    def test_scan_rejects_product_with_zero_stock(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': Decimal('25.50'),
            'stok': 0
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = self._call_scan_barcode()

        self.assertFalse(result['success'])
        self.assertIn('Stok Produk habis', result['message'])

    @patch('app.routes.get_db_connection')
    def test_scan_cannot_add_more_than_available_stock(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': Decimal('25.50'),
            'stok': 1
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection
        current_cart = [{
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': 25.5,
            'jumlah': 1,
            'subtotal': 25.5,
            'stok': 1
        }]

        result = self._call_scan_barcode(current_cart)

        self.assertFalse(result['success'])
        self.assertIn('Stok Produk tidak mencukupi', result['message'])

    @patch('app.routes.get_barang_by_id')
    @patch('app.routes.get_account_owner_id', return_value=2)
    def test_transaction_rejects_product_with_zero_stock(self, _get_owner_id, get_barang_by_id):
        get_barang_by_id.return_value = {
            'id': 7,
            'kode_barang': 'SKU-7',
            'nama_barang': 'Produk',
            'harga_jual': Decimal('25.50'),
            'stok': 0
        }

        with self.app.test_request_context(
            '/transaksi',
            method='POST',
            json={'barang_id': 7, 'jumlah': 1}
        ):
            session['user_id'] = 5
            response = transaksi()
            response, response_status = response if isinstance(response, tuple) else (response, 200)
            result = response.get_json()
            self.assertFalse(result['success'])
            self.assertEqual(response_status, 409)
            self.assertIn('Stok Produk habis', result['message'])
            self.assertNotIn('cart', session)

    @patch('app.routes.get_all_barang')
    @patch('app.routes.get_account_owner_id', return_value=2)
    def test_ajax_transaction_does_not_load_entire_catalog(self, _get_owner_id, get_all_barang):
        with self.app.test_request_context('/transaksi', method='POST', json={}):
            session['user_id'] = 5
            result = transaksi().get_json()

        self.assertFalse(result['success'])
        get_all_barang.assert_not_called()

    @patch('app.routes.get_db_connection')
    @patch('app.routes._role_has_permission', return_value=True)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_scanner_page_keeps_mobile_zoom_at_one_and_requests_720p(
        self, _access_is_valid, _has_permission, get_db_connection
    ):
        cursor = Mock()
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates')
        )
        app.secret_key = 'test-secret'

        @app.template_filter('id_number')
        def id_number(value):
            return str(value or 0)

        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 5, 'role': 'admin'})
            response = client.get('/scanner')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'ideal: isMobileCamera ? 1280 : 1280', response.data)
        self.assertIn(b'const scannerCameraEnabled = true', response.data)
        self.assertIn(b'const scannerExternalEnabled = true', response.data)
        self.assertIn(b'ideal: isMobileCamera ? 720 : 720', response.data)
        self.assertIn(b'frequency: isMobileCamera ? 15 : 10', response.data)
        self.assertIn(b'const zoom = 1;', response.data)
        self.assertIn(b"queueBarcodeScan(barcode, 'camera')", response.data)
        self.assertIn(b"queueBarcodeScan(barcode, 'external')", response.data)
        self.assertIn(
            b'JSON.stringify({ barcode: scan.barcode, mode: scan.source })',
            response.data
        )
        self.assertIn(b"if (scan.source === 'camera') playScanBeep();", response.data)
        self.assertNotIn(b'Math.max(1.5, minZoom)', response.data)
        self.assertIn(b'min-height: 360px', response.data)

    @patch('app.routes.get_all_kategori', return_value=[])
    @patch('app.routes.get_all_barang', return_value=[])
    @patch('app.routes.get_account_owner_id', return_value=5)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes._role_has_permission', return_value=True)
    def test_barang_page_renders_external_scanner_for_desktop_and_mobile(
        self, _has_permission, _admin_access_is_valid, _get_owner_id,
        _get_barang, _get_categories
    ):
        app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates')
        )
        app.secret_key = 'test-secret'

        @app.template_filter('id_number')
        def id_number(value):
            return str(value or 0)

        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 5, 'role': 'admin'})
            response = client.get('/barang')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertEqual(page.count('<input type="text" class="form-control" data-external-barcode'), 2)
        self.assertEqual(page.count('data-scan-mode="external"'), 2)
        self.assertIn('USB atau Bluetooth mode HID Keyboard', page)

    @patch(
        'app.routes._load_user_permissions',
        return_value={
            'menu.scanner': True,
            'feature.scanner_camera': False,
            'feature.scanner_external': True,
        }
    )
    @patch('app.routes._role_has_permission', return_value=True)
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_scanner_page_shows_only_enabled_mode(
        self, _access_is_valid, _has_permission, _load_permissions
    ):
        app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates')
        )
        app.secret_key = 'test-secret'

        @app.template_filter('id_number')
        def id_number(value):
            return str(value or 0)

        app.register_blueprint(main_bp)
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 17, 'role': 'admin'})
            response = client.get('/scanner')

        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="scanner-mode-button is-active d-none" id="scannerCameraMode"', page)
        self.assertIn('class="scanner-mode-button " id="scannerExternalMode"', page)
        self.assertIn('id="scannerCameraPanel" class="d-none"', page)
        self.assertIn('id="scannerExternalPanel" class="scanner-external-panel "', page)
        self.assertIn('const scannerCameraEnabled = false', page)
        self.assertIn('const scannerExternalEnabled = true', page)


if __name__ == '__main__':
    unittest.main()
