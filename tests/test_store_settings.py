import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask, session

from app.routes import (
    main_bp,
    _format_receipt_message,
    pengaturan_struk as receipt_settings_route,
    settings as settings_route,
)
from app.utils import get_store_settings


class StoreSettingsTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parent.parent / 'templates')
        )
        self.app.secret_key = 'test-secret'
        self.app.register_blueprint(main_bp)

    @patch('app.utils.get_db_connection')
    def test_settings_lookup_is_scoped_to_store_owner(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = {
            'owner_id': 12,
            'nama_toko': 'Toko Ilham',
            'low_stock_threshold': 4,
            'notification_email': 'ilham@example.com',
            'email_notification': 1,
        }
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        result = get_store_settings(12)

        self.assertEqual(result['nama_toko'], 'Toko Ilham')
        self.assertEqual(result['low_stock_threshold'], 4)
        cursor.execute.assert_called_once_with(
            'SELECT * FROM settings WHERE owner_id = %s LIMIT 1',
            (12,)
        )
        connection.close.assert_called_once()

    def test_receipt_message_formats_bold_text_and_escapes_html(self):
        result = _format_receipt_message('**Tebal**\n<script>contoh</script>')

        self.assertEqual(
            str(result),
            '<strong>Tebal</strong>\n&lt;script&gt;contoh&lt;/script&gt;',
        )

    @patch('app.routes.get_store_settings', return_value={'logo': None})
    @patch('app.routes.get_account_owner_id', return_value=12)
    @patch('app.routes.get_db_connection')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_settings_save_targets_only_current_owner(
        self, _access_valid, get_db_connection, _get_owner_id, _get_store_settings
    ):
        cursor = Mock()
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context(
            '/settings',
            method='POST',
            data={
                'nama_toko': 'Toko Ilham',
                'alamat': 'Bandung',
                'telepon': '08123456789',
                'email': 'toko@example.com',
                'notification_email': 'alerts@example.com',
                'low_stock_threshold': '4',
                'email_notification': '1',
            },
        ):
            session['user_id'] = 7
            session['role'] = 'admin'
            response = settings_route()

        self.assertEqual(response.status_code, 302)
        settings_call = next(
            call for call in cursor.execute.call_args_list
            if 'ON DUPLICATE KEY UPDATE' in call.args[0]
        )
        sql, parameters = settings_call.args
        self.assertIn('ON DUPLICATE KEY UPDATE', sql)
        self.assertNotIn('footer_message', sql)
        self.assertEqual(parameters[0], 12)
        self.assertEqual(parameters[5], 'alerts@example.com')
        self.assertEqual(parameters[8], 1)
        connection.commit.assert_called_once()
        self.assertEqual(connection.close.call_count, 2)

    @patch('app.routes.get_store_settings', return_value={'footer_message': 'Teks lama'})
    @patch('app.routes.get_account_owner_id', return_value=12)
    @patch('app.routes.get_db_connection')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes._role_has_permission', return_value=True)
    def test_receipt_settings_save_targets_only_current_owner(
        self, _role_has_permission, _access_valid, get_db_connection, _get_owner_id, _get_store_settings
    ):
        cursor = Mock()
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context(
            '/pengaturan-struk',
            method='POST',
            data={'footer_message': 'Terima kasih\n**Nama:** contoh\nBaris berikutnya'},
        ):
            session['user_id'] = 7
            session['role'] = 'admin'
            response = receipt_settings_route()

        self.assertEqual(response.status_code, 302)
        sql, parameters = cursor.execute.call_args.args
        self.assertIn('INSERT INTO settings (owner_id, footer_message)', sql)
        self.assertEqual(parameters, (12, 'Terima kasih\n**Nama:** contoh\nBaris berikutnya'))
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    @patch('app.routes.get_store_settings', return_value={
        'nama_toko': 'Toko Ilham',
        'alamat': 'Bandung',
        'telepon': '08123456789',
        'logo': None,
        'footer_message': 'Terima kasih',
    })
    @patch('app.routes.get_account_owner_id', return_value=12)
    @patch('app.routes.get_db_connection')
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes._role_has_permission', return_value=True)
    def test_receipt_settings_page_has_own_menu_and_preview(
        self, _role_has_permission, _access_valid, get_db_connection, _get_owner_id, _get_store_settings
    ):
        cursor = Mock()
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context('/pengaturan-struk'):
            session['user_id'] = 7
            session['role'] = 'admin'
            response = receipt_settings_route()

        self.assertIn('Simpan Teks Struk', response)
        self.assertIn('/pengaturan-struk', response)
        self.assertIn('Terima kasih', response)
        self.assertIn('<strong id="navBrandText">SICATAT.IN</strong>', response)


if __name__ == '__main__':
    unittest.main()
