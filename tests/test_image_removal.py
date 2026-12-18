import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask, session

from app.routes import (
    _remove_owned_upload,
    main_bp,
    profile as profile_route,
    settings as settings_route,
    umkm_profile as umkm_profile_route,
)


class ImageRemovalTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = 'test-secret'
        self.app.register_blueprint(main_bp)

    def test_removal_deletes_only_an_upload_owned_by_the_requested_account(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Flask(__name__, static_folder=directory)
            uploads = Path(directory) / 'uploads'
            uploads.mkdir()
            owned_file = uploads / 'user_7_avatar.png'
            other_file = uploads / 'user_8_avatar.png'
            owned_file.write_bytes(b'owned')
            other_file.write_bytes(b'other')

            with app.app_context():
                self.assertTrue(_remove_owned_upload('user_7_avatar.png', 'user_7_'))
                self.assertFalse(_remove_owned_upload('user_8_avatar.png', 'user_7_'))

            self.assertFalse(owned_file.exists())
            self.assertTrue(other_file.exists())

    @patch('app.routes._remove_owned_upload', return_value=True)
    @patch('app.routes.get_db_connection')
    @patch('app.routes.get_account_owner_id', return_value=12)
    @patch('app.routes.get_store_settings', return_value={
        'logo': 'store_12_example.png',
        'nama_toko': 'Toko',
        'low_stock_threshold': 10,
    })
    @patch('app.routes._admin_access_is_valid', return_value=True)
    @patch('app.routes._role_has_permission', return_value=True)
    def test_store_logo_delete_clears_only_the_current_store_logo(
        self, _role_has_permission, _access_valid, _get_store_settings, _get_owner_id,
        get_db_connection, remove_owned_upload
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'logo': 'store_12_example.png'}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context(
            '/settings', method='POST', data={'remove_logo': '1'}
        ):
            session.update({'user_id': 7, 'role': 'admin'})
            response = settings_route()
            self.assertEqual(response.status_code, 302)

        query, parameters = cursor.execute.call_args_list[-1].args
        self.assertIn('UPDATE settings SET logo = NULL', query)
        self.assertEqual(parameters, (12,))
        remove_owned_upload.assert_called_once_with(
            'store_12_example.png', 'store_12_'
        )
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    @patch('app.routes._remove_owned_upload', return_value=True)
    @patch('app.routes.get_db_connection')
    @patch('app.routes.get_user_by_id', return_value={
        'username': 'owner',
        'nama_lengkap': 'Owner',
        'role': 'admin',
        'profile_photo': 'user_7_avatar.png',
    })
    @patch('app.routes._admin_access_is_valid', return_value=True)
    def test_profile_photo_delete_clears_database_and_session(
        self, _access_valid, _get_user, get_db_connection, remove_owned_upload
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'profile_photo': 'user_7_avatar.png'}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context(
            '/profile', method='POST', data={'remove_profile_photo': '1'}
        ):
            session.update({
                'user_id': 7,
                'role': 'admin',
                'profile_photo': 'user_7_avatar.png',
            })
            response = profile_route()
            self.assertEqual(response.status_code, 302)
            self.assertNotIn('profile_photo', session)

        update = cursor.execute.call_args_list[-1]
        self.assertIn('UPDATE users SET profile_photo = NULL', update.args[0])
        self.assertEqual(update.args[1], (7,))
        remove_owned_upload.assert_called_once_with(
            'user_7_avatar.png', 'user_7_'
        )
        connection.commit.assert_called_once()
        connection.close.assert_called_once()

    @patch('app.routes._remove_owned_upload', return_value=True)
    @patch('app.routes.get_db_connection')
    @patch('app.routes._umkm_access_is_valid', return_value=True)
    def test_umkm_profile_photo_delete_clears_database_and_session(
        self, _access_valid, get_db_connection, remove_owned_upload
    ):
        cursor = Mock()
        cursor.fetchone.return_value = {'profile_photo': 'umkm_7_example.png'}
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        with self.app.test_request_context(
            '/umkm/akun-saya',
            method='POST',
            data={'remove_profile_photo': '1', 'csrf_token': 'token'}
        ):
            session.update({
                'user_id': 7,
                'role': 'umkm',
                'profile_photo': 'umkm_7_example.png',
            })
            response = umkm_profile_route()
            self.assertEqual(response.status_code, 302)
            self.assertNotIn('profile_photo', session)

        update = cursor.execute.call_args_list[-1]
        self.assertIn('UPDATE users SET profile_photo = NULL', update.args[0])
        self.assertEqual(update.args[1], (7,))
        remove_owned_upload.assert_called_once_with(
            'umkm_7_example.png', 'umkm_7_'
        )
        connection.commit.assert_called_once()
        connection.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
