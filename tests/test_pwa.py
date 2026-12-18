import json
import re
import unittest
from html import unescape
from unittest.mock import patch

from flask import Flask

from app.routes import main_bp


class ProgressiveWebAppTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(
            __name__,
            template_folder='../templates',
            static_folder='../static',
        )
        self.app.secret_key = 'test-secret'
        self.app.register_blueprint(main_bp)
        self.client = self.app.test_client()

    def test_navigation_uses_dom_replacement_and_preserves_shell(self):
        with open('static/js/navigation-scroll.js', 'r', encoding='utf-8') as script_file:
            script = script_file.read()

        self.assertIn('replaceWith(incomingContent)', script)
        self.assertIn('window.sicatatinRenderPageHtml', script)
        self.assertNotIn('document.write', script)
        self.assertNotIn('document.open', script)
        self.assertIn("document.body.dataset.resetNavigation === 'true'", script)
        self.assertIn("normalizePath(linkUrl.pathname) === currentPath", script)
        self.assertIn("'.app-sidebar .sidebar-link.active'", script)
        self.assertNotIn('sidebarScrollKey', script)
        self.assertIn('navigationCleared = true', script)
        self.assertIn('window.sessionStorage.removeItem(scrollKey)', script)

    def test_logout_clears_the_authenticated_session(self):
        with self.client.session_transaction() as browser_session:
            browser_session.update({
                'user_id': 3,
                'role': 'admin',
                'navigation_reset': True,
            })

        response = self.client.get('/logout')

        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as browser_session:
            self.assertEqual(dict(browser_session), {})

    def test_complete_features_include_integrated_umkm_menu(self):
        with open('templates/index.html', 'r', encoding='utf-8') as template_file:
            template = template_file.read()

        complete_features = template[
            template.index('<section class="section features" id="fitur"'):
            template.index('<dialog class="feature-dialog"', template.index('<section class="section features" id="fitur"'))
        ]

        self.assertIn('data-feature-group="umkm"', complete_features)
        self.assertIn('Ringkasan Pembukuan', complete_features)
        self.assertIn('Jurnal umum', complete_features)
        self.assertIn('Laporan keuangan', complete_features)
        self.assertNotIn('Aplikasi terpisah', complete_features)

    def test_app_entry_redirects_logged_out_users_to_standalone_login(self):
        response = self.client.get('/app-entry')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/login?app=1')

    def test_app_entry_redirects_authenticated_users_to_dashboard(self):
        with self.client.session_transaction() as browser_session:
            browser_session.update({'user_id': 3, 'role': 'umkm'})

        response = self.client.get('/app-entry')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/umkm/')

    def test_manifest_declares_standalone_login_entrypoint(self):
        response = self.client.get('/manifest.json')

        self.assertEqual(response.status_code, 200)
        self.assertIn('application/manifest+json', response.content_type)
        self.assertEqual(response.headers['Cache-Control'], 'no-cache')
        manifest = json.loads(response.get_data(as_text=True))
        response.close()
        self.assertEqual(manifest['start_url'], '/app-entry')
        self.assertEqual(manifest['display'], 'standalone')
        self.assertEqual(manifest['background_color'], '#ffffff')
        self.assertEqual(manifest['theme_color'], '#0b1533')
        self.assertEqual(
            manifest['icons'][0]['src'],
            '/static/pwa/icons/icon-192-rounded.png?v=4',
        )
        for icon_definition in manifest['icons']:
            with self.subTest(icon=icon_definition['src']):
                icon = self.client.get(icon_definition['src'])
                self.assertEqual(icon.status_code, 200)
                self.assertIn('image/png', icon.content_type)
                icon.close()

    def test_expired_login_redirect_displays_login_without_landing_page(self):
        response = self.client.get('/dashboard')

        self.assertEqual(response.status_code, 302)
        login = self.client.get(response.headers['Location'])
        self.assertEqual(login.status_code, 200)
        self.assertIn('Masuk ke akun Anda', login.get_data(as_text=True))
        self.assertNotIn('Kasir Pintar, Transaksi Lebih Mudah', login.get_data(as_text=True))

    def test_admin_guide_link_and_pdf_are_available(self):
        login = self.client.get('/login?app=1')
        page = login.get_data(as_text=True)

        self.assertEqual(login.status_code, 200)
        self.assertLess(page.index('Masuk ke dashboard'), page.index('Buku Panduan Admin'))
        self.assertIn('href="/panduan-admin"', page)

        guide = self.client.get('/panduan-admin')
        try:
            self.assertEqual(guide.status_code, 200)
            self.assertEqual(guide.mimetype, 'application/pdf')
            self.assertTrue(guide.data.startswith(b'%PDF-'))
        finally:
            guide.close()

    @patch('app.routes.get_db_connection', return_value=None)
    def test_website_homepage_shows_landing_page_before_login_and_includes_loading_overlay(self, _connection):
        response = self.client.get('/')
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("if (window.location.hash === '#login' || $('#loginError')) openLogin();", page)
        self.assertIn('loginLoadingOverlay', page)
        self.assertIn('/static/pwa/icons/cart-white.png', page)
        self.assertIn('/static/pwa/icons/icon-192-rounded.png?v=4', page)
        self.assertIn('/static/js/login-loading.js', page)
        self.assertIn('@media (min-width:1600px)', page)
        self.assertIn('--container:min(94vw,2400px)', page)
        self.assertIn('font-size:clamp(16px,.94vw,18px)', page)

    @patch('app.routes.get_db_connection', return_value=None)
    def test_homepage_lists_admin_and_integrated_umkm_bookkeeping_features(self, _connection):
        response = self.client.get('/')
        page = response.get_data(as_text=True)
        complete_section = unescape(
            page.split('<section class="section features" id="fitur"', 1)[1]
            .split('<dialog class="feature-dialog"', 1)[0]
        )

        self.assertEqual(response.status_code, 200)
        for feature in (
            'Dashboard toko', 'Kasir & transaksi', 'Scanner barcode',
            'Riwayat transaksi', 'Kas & shift', 'Manajemen barang',
            'Kategori produk', 'Barcode & label', 'Stok barang',
            'Riwayat Mutasi Stok',
            'Pembelian & stok masuk', 'Supplier', 'Retur Supplier',
            'Member & pelanggan',
            'Laporan penjualan', 'Barang terlaris', 'Pengguna kasir',
            'Hak akses kasir', 'Log aktivitas', 'Backup & restore',
            'Pengaturan toko', 'Pengaturan struk', 'Profil akun',
            'Akun Pembukuan UMKM',
        ):
            with self.subTest(feature=feature):
                self.assertIn(f'<h3>{feature}</h3>', complete_section)
        for feature in (
            'Ringkasan Pembukuan',
            'Aktivitas kasir', 'Daftar akun', 'Jurnal umum',
            'Piutang', 'Hutang', 'Buku besar', 'Laporan keuangan',
            'Akun Saya Pembukuan',
        ):
            with self.subTest(feature=feature):
                self.assertIn(f'<h3>{feature}</h3>', complete_section)
        self.assertIn('Modul dalam website', complete_section)
        self.assertIn('Pembukuan UMKM', complete_section)
        self.assertNotIn('Aplikasi terpisah', complete_section)
        feature_keys = re.findall(r'data-feature-key="([^"]+)"', complete_section)
        feature_details = page.split('const featureDetails = {', 1)[1].split('\n  };', 1)[0]
        detail_keys = {
            plain_key or quoted_key
            for quoted_key, plain_key in re.findall(
                r"^    (?:'([^']+)'|([a-z][a-z-]*)): \{",
                feature_details,
                re.MULTILINE,
            )
        }
        self.assertEqual(len(feature_keys), 33)
        self.assertEqual(len(set(feature_keys)), len(feature_keys))
        self.assertEqual(set(feature_keys), detail_keys)
        self.assertEqual(complete_section.count('role="button"'), 33)
        self.assertEqual(complete_section.count('data-feature-group="umkm"'), 9)
        self.assertIn('<dialog class="feature-dialog" id="featureDialog" aria-modal="true"', page)
        self.assertIn('id="featureDialogBadge"', page)
        self.assertIn("card.dataset.featureGroup === 'umkm'", page)
        self.assertIn("event.key !== 'Enter' && event.key !== ' '", page)
        self.assertIn("event.key === 'Escape' && featureDialog.open", page)
        self.assertIn('@keyframes featureDialogEnter', page)
        self.assertIn('.feature-dialog[open]{animation:featureDialogEnter', page)
        self.assertIn('Pindai barcode dengan kamera perangkat atau scanner eksternal.', page)
        self.assertIn('Kamera: arahkan barcode ke kamera perangkat.', page)
        self.assertIn('scanner USB/Bluetooth mode HID Keyboard', page)
        self.assertIn('jumlah sebelum dan sesudah, alasan', complete_section)
        self.assertIn('referensi transaksi, dan nama pengguna.', page)
        self.assertIn('barang rusak atau kedaluwarsa', complete_section)
        self.assertIn('Stok diperbarui dan riwayat retur', page)
        self.assertIn('Tutup transaksi kasir harian menjadi jurnal', page)
        self.assertIn('Neraca saldo, laba-rugi, arus kas, dan laporan perubahan modal.', page)
        self.assertIn('Unduh laporan dalam format PDF siap cetak dan Excel.', page)
        self.assertIn('Pembukuan UMKM terpisah:', page)
        self.assertNotIn('Super Admin', complete_section)

    @patch('app.routes.get_db_connection', return_value=None)
    @patch('app.routes._login_throttled', return_value=False)
    def test_pwa_login_error_keeps_standalone_login_screen(self, _throttled, _connection):
        with self.client.session_transaction() as browser_session:
            browser_session['_csrf_token'] = 'test-token'

        response = self.client.post('/login?app=1', data={
            'csrf_token': 'test-token',
            'username': 'test-user',
            'password': 'incorrect',
        })
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('Gagal terhubung ke database!', page)
        self.assertNotIn('Kasir Pintar, Transaksi Lebih Mudah', page)

    def test_service_worker_has_root_scope_and_does_not_cache_pages(self):
        response = self.client.get('/service-worker.js')
        script = response.get_data(as_text=True)
        response.close()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Service-Worker-Allowed'], '/')
        self.assertIn("requestUrl.pathname.startsWith(path)", script)
        self.assertNotIn("caches.match(request)", script)


if __name__ == '__main__':
    unittest.main()
