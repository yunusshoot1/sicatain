import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

from app.routes import main_bp
from app.utils import delete_kategori, update_kategori


class CategoryManagementTest(unittest.TestCase):
    @patch('app.utils.get_db_connection')
    def test_update_rejects_a_category_not_owned_by_the_store(self, get_db_connection):
        cursor = Mock()
        cursor.fetchone.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        updated = update_kategori(4, 'BARU', '', user_id=8)

        self.assertFalse(updated)
        cursor.execute.assert_called_once_with(
            'SELECT id FROM kategori WHERE id = %s AND user_id = %s',
            (4, 8)
        )
        connection.commit.assert_not_called()

    @patch('app.utils.get_db_connection')
    def test_delete_reports_false_when_category_was_not_deleted(self, get_db_connection):
        cursor = Mock()
        cursor.rowcount = 0
        connection = Mock()
        connection.cursor.return_value = cursor
        get_db_connection.return_value = connection

        deleted = delete_kategori(4, user_id=8)

        self.assertFalse(deleted)
        connection.commit.assert_called_once()

    def test_shared_categories_render_without_edit_or_delete_actions(self):
        root = Path(__file__).resolve().parent.parent
        app = Flask(__name__, template_folder=str(root / 'templates'))
        app.secret_key = 'test-secret'

        @app.template_filter('id_number')
        def id_number(value):
            return str(value or 0)

        app.register_blueprint(main_bp)
        categories = [
            {'id': 4, 'nama_kategori': 'Bawaan', 'user_id': None},
            {'id': 5, 'nama_kategori': 'Toko', 'user_id': 8},
        ]
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session.update({'user_id': 8, 'role': 'admin'})

            with patch('app.routes._admin_access_is_valid', return_value=True), \
                    patch('app.routes._role_has_permission', return_value=True), \
                    patch('app.routes._load_user_permissions', return_value={}), \
                    patch('app.routes.get_all_kategori', return_value=categories):
                response = client.get('/kategori')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('Bersama', page)
        self.assertNotIn('data-bs-target="#editModal4"', page)
        self.assertIn('data-bs-target="#editModal5"', page)
        self.assertNotIn('name="kategori_id" value="4"', page)


if __name__ == '__main__':
    unittest.main()
