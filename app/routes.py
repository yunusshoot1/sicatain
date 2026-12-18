from flask import Blueprint, abort, current_app, g, get_flashed_messages, make_response, render_template, request, redirect, url_for, session, flash, jsonify, send_from_directory
from functools import wraps
import os
import io
import json
import re
import hashlib
import mysql.connector
from mysql.connector import Error
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import uuid
import secrets
import hmac
import time
import threading
from typing import Optional
from werkzeug.utils import secure_filename
from markupsafe import Markup, escape
from app import get_db_connection
from app.security import hash_password, verify_password
from app.notifications import crossed_low_stock_threshold, send_low_stock_email
from app.utils import (
    get_all_barang, get_barang_by_id, add_barang, update_barang, delete_barang, barang_has_related_transactions,
    get_all_kategori, add_kategori, update_kategori, delete_kategori,
    get_all_barcode_produk, get_barcode_produk_by_id, add_barcode_produk, update_barcode_produk, delete_barcode_produk,
    get_all_users, add_user, update_user, delete_user, get_user_by_id,
    delete_user_transaction_history,
    get_account_owner_id, get_all_members, get_member_by_id, get_member_by_name, add_member, update_member, delete_member,
    calculate_cart_item_totals, parse_indonesian_number, record_stock_mutation,
    generate_transaction_code, save_transaksi, get_transactions, get_transaction_detail,
    get_dashboard_data, get_laporan_data, export_to_pdf, export_to_excel, export_barcode_produk_to_pdf,
    get_store_settings
)
from app.accounting import (
    _statement_balance, account_totals, close_pos_day, get_accounts,
    get_financial_reports, get_journal_lines, get_pending_pos_days,
    get_pos_day_summary, get_pos_journal_detail, get_subledger_data,
    post_opening_balance_journal, post_subledger_transaction,
    seed_chart_accounts, sync_auto_pos_closings, validate_journal_lines
)
from app.umkm_exports import export_umkm_report_excel, export_umkm_report_pdf
from app.retail import (
    add_cash_movement, adjust_stock, close_cash_shift, get_cash_shift_page_data,
    get_open_cash_shift, get_stock_mutations, open_cash_shift, save_purchase,
    save_sales_return, save_supplier_return, STOCK_MUTATION_LABELS,
)
from app.subscriptions import (
    build_subscription_payment_link, build_subscription_whatsapp_link, format_indonesian_date,
    format_subscription_amount, get_subscription_for_owner, jakarta_today,
    normalize_whatsapp_phone, parse_subscription_date, renewed_due_date, subscription_is_locked,
    subscription_state, validate_reminder_email, validate_subscription_details,
)
from app.payment_reminders import retry_subscription_payment_reminder
from app.subscription_emails import (
    build_payment_confirmation_email, build_subscription_saved_email,
)
from app.subscription_notifications import (
    queue_subscription_notification, retry_subscription_notification,
)

main_bp = Blueprint('main', __name__)
_LOGIN_FAILURES = {}
_LOGIN_FAILURE_LOCK = threading.Lock()
INITIAL_CUSTOMER_SUBSCRIPTION_AMOUNT = Decimal('35000.00')


def _send_low_stock_alert(settings, products):
    if not products or not int(settings.get('email_notification') or 0):
        return
    try:
        send_low_stock_email(settings, products)
    except RuntimeError as error:
        current_app.logger.exception('Notifikasi stok rendah gagal dikirim.')
        flash(f'Data stok tersimpan, tetapi email notifikasi stok gagal dikirim: {error}', 'warning')


def _apply_member_discount_to_item(item, discount_percent):
    if item.get('diskon_sumber') == 'manual':
        return calculate_cart_item_totals(item)
    if discount_percent > 0:
        item.update({
            'diskon_tipe': 'persen',
            'diskon_nilai': discount_percent,
            'diskon_sumber': 'member',
        })
    else:
        item.update({
            'diskon_tipe': 'none',
            'diskon_nilai': 0,
            'diskon_sumber': 'none',
        })
    return calculate_cart_item_totals(item)


def _clear_member_discounts(cart):
    for index, item in enumerate(cart):
        if item.get('diskon_sumber') == 'member':
            item.update({
                'diskon_tipe': 'none',
                'diskon_nilai': 0,
                'diskon_sumber': 'none',
            })
            cart[index] = calculate_cart_item_totals(item)


def _apply_saved_member_discount(item):
    member_id = session.get('cart_member_id')
    if not member_id:
        return calculate_cart_item_totals(item)
    return _apply_member_discount_to_item(
        item, float(session.get('cart_member_discount_percent') or 0)
    )


def _remove_owned_upload(filename, prefix):
    if not filename:
        return True
    if os.path.basename(filename) != filename or not filename.startswith(prefix):
        current_app.logger.warning('Skipping deletion of an upload outside its owner scope.')
        return False

    upload_folder = os.path.realpath(os.path.join(current_app.static_folder, 'uploads'))
    file_path = os.path.realpath(os.path.join(upload_folder, filename))
    try:
        if os.path.commonpath((upload_folder, file_path)) != upload_folder:
            current_app.logger.warning('Skipping deletion of an upload outside the upload folder.')
            return False
    except ValueError:
        current_app.logger.warning('Skipping deletion of an upload outside the upload folder.')
        return False

    try:
        os.remove(file_path)
    except FileNotFoundError:
        return True
    except OSError:
        current_app.logger.exception('Uploaded image could not be removed from disk.')
        return False
    return True


@main_bp.app_template_filter('receipt_message')
def _format_receipt_message(value):
    text = str(value or '')
    rendered = []
    position = 0
    for match in re.finditer(r'\*\*(.+?)\*\*', text, re.DOTALL):
        rendered.append(escape(text[position:match.start()]))
        rendered.append(Markup('<strong>') + escape(match.group(1)) + Markup('</strong>'))
        position = match.end()
    rendered.append(escape(text[position:]))
    return Markup('').join(rendered)


def _login_throttled(ip_address):
    now = time.monotonic()
    with _LOGIN_FAILURE_LOCK:
        attempts, blocked_until = _LOGIN_FAILURES.get(ip_address, ([], 0))
        if now < blocked_until:
            return True
        attempts = [stamp for stamp in attempts if now - stamp < 600]
        _LOGIN_FAILURES[ip_address] = (attempts, blocked_until)
        return False


def _note_login_failure(ip_address):
    now = time.monotonic()
    with _LOGIN_FAILURE_LOCK:
        attempts, blocked_until = _LOGIN_FAILURES.get(ip_address, ([], 0))
        attempts = [stamp for stamp in attempts if now - stamp < 600]
        attempts.append(now)
        if len(attempts) >= 8:
            blocked_until = now + 600
            attempts = []
        _LOGIN_FAILURES[ip_address] = (attempts, blocked_until)
        if len(_LOGIN_FAILURES) > 10000:
            expired = [key for key, (_, until) in _LOGIN_FAILURES.items() if until < now]
            for key in expired[:5000]:
                _LOGIN_FAILURES.pop(key, None)


def _clear_login_failures(ip_address):
    with _LOGIN_FAILURE_LOCK:
        _LOGIN_FAILURES.pop(ip_address, None)

ROUTE_PERMISSIONS = {
    'menu.transaksi': {
        'main.transaksi', 'main.update_cart', 'main.checkout', 'main.cetak_struk',
        'main.member_lookup'
    },
    'menu.scanner': {'main.scanner', 'main.scan_barcode'},
    'feature.scanner_camera': set(),
    'feature.scanner_external': set(),
    'menu.riwayat_transaksi': {
        'main.riwayat_transaksi', 'main.hapus_transaksi',
        'main.batalkan_transaksi',
    },
    'menu.kas_shift': {'main.kas_shift'},
    'menu.retur_supplier': {'main.retur_supplier'},
    'menu.retur_penjualan': {'main.retur_penjualan'},
    'menu.mutasi_stok': {'main.mutasi_stok'},
    'menu.barang': {'main.barang'},
    'menu.barcode_produk': {'main.barcode_produk', 'main.download_barcode_produk_pdf'},
    'menu.kategori': {'main.kategori'},
    'menu.member': {'main.member'},
    'menu.stok_barang': {'main.stok_barang'},
    'menu.barang_terlaris': {'main.barang_terlaris'},
    'menu.pengguna': {'main.pengguna'},
    'menu.laporan': {'main.laporan'},
    'menu.settings': {'main.settings'},
    'menu.pengaturan_struk': {'main.pengaturan_struk'},
}
PERMISSION_LABELS = {
    'menu.transaksi': 'Transaksi',
    'menu.scanner': 'Scanner',
    'feature.scanner_camera': 'Scanner - Kamera',
    'feature.scanner_external': 'Scanner - Eksternal',
    'menu.riwayat_transaksi': 'Riwayat Transaksi',
    'menu.kas_shift': 'Kas / Shift',
    'menu.retur_supplier': 'Retur Supplier',
    'menu.retur_penjualan': 'Retur Penjualan',
    'menu.mutasi_stok': 'Riwayat Mutasi Stok',
    'menu.barang': 'Barang',
    'menu.stok_barang': 'Stok Barang',
    'menu.barang_terlaris': 'Barang Terlaris',
    'menu.barcode_produk': 'Barcode Produk',
    'menu.kategori': 'Kategori',
    'menu.member': 'Member',
    'menu.pengguna': 'Pengguna',
    'menu.laporan': 'Laporan',
    'menu.settings': 'Pengaturan',
    'menu.pengaturan_struk': 'Pengaturan Struk',
}

LEGACY_PERMISSION_KEYS = {
    'menu.transaksi': 'pos.access',
    'menu.scanner': 'pos.access',
    'feature.scanner_camera': 'pos.access',
    'feature.scanner_external': 'pos.access',
    'menu.riwayat_transaksi': 'reports.view',
    'menu.kas_shift': 'cash_shift.access',
    'menu.retur_supplier': 'inventory.manage',
    'menu.retur_penjualan': 'inventory.manage',
    'menu.mutasi_stok': 'inventory.manage',
    'menu.barang': 'inventory.manage',
    'menu.stok_barang': 'inventory.manage',
    'menu.barcode_produk': 'inventory.manage',
    'menu.kategori': 'inventory.manage',
    'menu.member': 'inventory.manage',
    'menu.barang_terlaris': 'inventory.manage',
    'menu.pengguna': 'users.manage',
    'menu.laporan': 'reports.view',
    'menu.settings': 'settings.manage',
    'menu.pengaturan_struk': 'settings.manage',
}
KASIR_PERMISSION_KEYS = {
    'menu.transaksi', 'menu.scanner', 'menu.riwayat_transaksi',
    'menu.kas_shift', 'menu.barang', 'menu.stok_barang',
    'menu.barang_terlaris', 'menu.laporan', 'menu.retur_supplier',
    'menu.retur_penjualan'
}
KASIR_PERMISSION_ORDER = tuple(
    permission for permission in ROUTE_PERMISSIONS
    if permission in KASIR_PERMISSION_KEYS
)
KASIR_NEW_PERMISSION_KEYS = {
    'menu.barang', 'menu.stok_barang', 'menu.barang_terlaris',
    'menu.retur_supplier', 'menu.retur_penjualan'
}
SHARED_POS_ENDPOINTS = {
    'main.update_cart', 'main.checkout', 'main.cetak_struk', 'main.member_lookup'
}


def _default_permission(role, permission, inherited_permissions):
    if role == 'kasir' and permission in KASIR_NEW_PERMISSION_KEYS:
        return False
    legacy_key = LEGACY_PERMISSION_KEYS[permission]
    return inherited_permissions.get(legacy_key, True)


def _permission_for_endpoint(endpoint):
    return next((permission for permission, endpoints in ROUTE_PERMISSIONS.items() if endpoint in endpoints), None)


def _permissions_for_request(endpoint, method):
    if endpoint in SHARED_POS_ENDPOINTS or (endpoint == 'main.transaksi' and method == 'POST'):
        return ('menu.transaksi', 'menu.scanner')
    permission = _permission_for_endpoint(endpoint)
    return (permission,) if permission else ()


def _load_user_permissions(role, user_id=None):
    permissions = {permission: False for permission in ROUTE_PERMISSIONS}
    if role == 'web_admin':
        return {permission: True for permission in ROUTE_PERMISSIONS}
    if role not in {'admin', 'kasir'}:
        return permissions

    connection = get_db_connection()
    if not connection:
        return permissions
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            'SELECT permission_key,is_allowed FROM role_permissions WHERE role=%s',
            (role,)
        )
        role_permissions = {
            row['permission_key']: bool(row['is_allowed'])
            for row in cursor.fetchall()
        }
        user_permissions = {}
        if user_id is not None:
            cursor.execute(
                'SELECT permission_key,is_allowed FROM user_permissions WHERE user_id=%s',
                (user_id,)
            )
            user_permissions = {
                row['permission_key']: bool(row['is_allowed'])
                for row in cursor.fetchall()
            }

        for permission in ROUTE_PERMISSIONS:
            if role == 'kasir' and permission not in KASIR_PERMISSION_KEYS:
                continue
            permissions[permission] = user_permissions.get(
                permission,
                _default_permission(role, permission, role_permissions)
            )
        return permissions
    except Error:
        current_app.logger.exception('Hak akses pengguna gagal dimuat.')
        return permissions
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _role_has_permission(role, permission, user_id=None):
    if not permission or role == 'web_admin':
        return True
    if role not in {'admin', 'kasir'}:
        return False
    if role == 'kasir' and permission not in KASIR_PERMISSION_KEYS:
        return False

    connection = get_db_connection()
    if not connection:
        return False
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        if user_id is not None:
            cursor.execute(
                'SELECT is_allowed FROM user_permissions WHERE user_id=%s AND permission_key=%s',
                (user_id, permission)
            )
            row = cursor.fetchone()
            if row is not None:
                return bool(row['is_allowed'])

        legacy_key = LEGACY_PERMISSION_KEYS.get(permission)
        if not legacy_key:
            return False
        cursor.execute(
            'SELECT is_allowed FROM role_permissions WHERE role=%s AND permission_key=%s',
            (role, legacy_key)
        )
        row = cursor.fetchone()
        inherited_permissions = {legacy_key: bool(row['is_allowed'])} if row else {}
        return _default_permission(role, permission, inherited_permissions)
    except Error:
        current_app.logger.exception('Hak akses menu gagal diverifikasi.')
        return False
    finally:
        if cursor:
            cursor.close()
        connection.close()


@main_bp.app_context_processor
def inject_csrf_token():
    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_urlsafe(32)
    role = session.get('role')
    user_permissions = _load_user_permissions(role, session.get('user_id'))
    subscription_notice = None
    if role == 'admin' and session.get('user_id'):
        try:
            subscription = get_subscription_for_owner(session['user_id'])
            state = subscription_state(subscription)
            if state['is_due_soon'] and not state['is_locked']:
                subscription_notice = {
                    **subscription,
                    **state,
                    'due_on_text': format_indonesian_date(subscription['due_on']),
                }
        except (Error, RuntimeError):
            current_app.logger.exception('Notifikasi langganan tidak dapat dimuat.')
    return {
        'csrf_token': session['_csrf_token'],
        'subscription_notice': subscription_notice,
        'can_permission': lambda current_role, permission: (
            True if current_role == 'web_admin' else user_permissions.get(permission, False)
        )
    }


@main_bp.before_app_request
def protect_sensitive_posts():
    protected = {
        'main.admin_web', 'main.system_users', 'main.system_roles',
        'main.kasir_permissions',
        'main.admin_umkm_accounts',
        'main.profile', 'main.pengguna', 'main.settings', 'main.pengaturan_struk', 'main.login',
        'main.api_toggle_user', 'main.api_bulk_action',
        'main.api_update_dates', 'main.submit_testimonial', 'main.umkm_profile',
        'main.batalkan_transaksi', 'main.umkm_close_pos_day',
        'main.umkm_opening_balance'
    }
    protected.update({
        'main.kas_shift', 'main.supplier', 'main.pembelian',
        'main.retur_supplier', 'main.retur_penjualan', 'main.mutasi_stok'
    })
    if request.method == 'POST' and request.endpoint in protected:
        supplied = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token', '')
        expected = session.get('_csrf_token', '')
        if not expected or not supplied or not hmac.compare_digest(expected, supplied):
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                response = jsonify(success=False, message='Sesi keamanan halaman sudah berubah. Muat ulang halaman lalu coba kirim kembali.')
                response.status_code = 400
                response.headers['Cache-Control'] = 'no-store, private'
                return response
            abort(400, description='Invalid or missing CSRF token.')
    if (
        session.get('role') == 'admin'
        and session.get('user_id')
        and request.endpoint not in {'main.subscription_locked', 'main.logout', 'static'}
    ):
        try:
            subscription = get_subscription_for_owner(session['user_id'])
        except (Error, RuntimeError):
            current_app.logger.exception('Status langganan gagal diverifikasi.')
            abort(503, description='Status langganan tidak dapat diverifikasi. Coba kembali.')
        if subscription_is_locked(subscription):
            return redirect(url_for('main.subscription_locked'))
    if session.get('credentials_change_required') and request.endpoint not in {
        'main.profile', 'main.logout', 'static'
    }:
        return redirect(url_for('main.profile'))

def _parse_access_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

def _admin_access_is_valid(user_id):
    connection = get_db_connection()
    if not connection:
        return False

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT role, is_active, active_from, active_until FROM users WHERE id = %s",
            (user_id,)
        )
        user = cursor.fetchone()
        cursor.close()
        connection.close()
        if not user or user.get('role') != 'admin':
            return False

        now = datetime.now()
        active_from = _parse_access_datetime(user.get('active_from'))
        active_until = _parse_access_datetime(user.get('active_until'))
        return (
            int(user.get('is_active') or 0) == 1
            and (not active_from or now >= active_from)
            and (not active_until or now <= active_until)
        )
    except Exception:
        try:
            connection.close()
        except Exception:
            pass
        return False


def _cashier_access_is_valid(user_id):
    connection = get_db_connection()
    if not connection:
        return False
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT role, is_active FROM users WHERE id = %s", (user_id,))
        user = cursor.fetchone()
        return bool(user and user.get('role') == 'kasir' and int(user.get('is_active') or 0) == 1)
    except Exception:
        return False
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _umkm_access_is_valid(user_id):
    connection = get_db_connection()
    if not connection:
        return None

    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """SELECT u.role, u.umkm_access_managed, u.is_active, u.active_from,
                      u.active_until, u.pos_owner_id,
                      pos.id AS linked_admin_id, pos.is_active AS pos_is_active,
                      pos.active_from AS pos_active_from,
                      pos.active_until AS pos_active_until,
                      sub.due_on AS pos_subscription_due_on
               FROM users u
               LEFT JOIN users pos ON pos.id = u.pos_owner_id AND pos.role = 'admin'
               LEFT JOIN subscriptions sub ON sub.owner_id = pos.id
               WHERE u.id = %s""",
            (user_id,)
        )
        user = cursor.fetchone()
        if not user or user.get('role') != 'umkm':
            return False
        if user.get('pos_owner_id') is not None:
            if not user.get('linked_admin_id'):
                return False

            pos_active_from = _parse_access_datetime(user.get('pos_active_from'))
            pos_active_until = _parse_access_datetime(user.get('pos_active_until'))
            now = datetime.now()
            if (
                int(user.get('pos_is_active') or 0) != 1
                or (pos_active_from and now < pos_active_from)
                or (pos_active_until and now > pos_active_until)
                or (
                    user.get('pos_subscription_due_on')
                    and subscription_is_locked({
                        'due_on': user['pos_subscription_due_on']
                    })
                )
            ):
                return False
        if int(user.get('umkm_access_managed') or 0) != 1:
            return True

        now = datetime.now()
        active_from = _parse_access_datetime(user.get('active_from'))
        active_until = _parse_access_datetime(user.get('active_until'))
        return (
            int(user.get('is_active') or 0) == 1
            and (not active_from or now >= active_from)
            and (not active_until or now <= active_until)
        )
    except Error as error:
        print(f"Error checking UMKM access: {error}")
        return None
    finally:
        if cursor:
            cursor.close()
        connection.close()


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify(success=False, message='Sesi login sudah berakhir. Masuk kembali lalu coba buat akun lagi.'), 401
            return redirect(url_for('main.login'))
        g.navigation_reset = session.get('navigation_reset', False)
        if session.get('password_change_required') and not session.get('credentials_change_required'):
            if session.get('role') == 'umkm':
                # The UMKM profile page is where UMKM users change their
                # password. Redirecting it to itself creates an endless 302
                # loop for accounts that still need to change their password.
                if request.endpoint != 'main.umkm_profile':
                    return redirect(url_for('main.umkm_profile'))
            if request.endpoint not in {'main.profile', 'main.logout', 'static'}:
                if session.get('role') != 'umkm':
                    return redirect(url_for('main.profile'))
        if session.get('role') == 'web_admin' and request.endpoint not in {
            'main.dashboard', 'main.admin_web', 'main.system_users',
            'main.system_roles',
            'main.profile', 'main.logout', 'static'
        }:
            return redirect(url_for('main.admin_web'))
        if session.get('role') == 'umkm' and request.endpoint not in {
            'main.umkm_dashboard', 'main.umkm_cashier_sales', 'main.umkm_accounts',
            'main.umkm_opening_balance',
            'main.umkm_journals', 'main.umkm_close_pos_day',
            'main.umkm_ledger', 'main.umkm_reports',
            'main.umkm_reports_pdf', 'main.umkm_reports_excel',
            'main.umkm_profile', 'main.profile',
            'main.umkm_receivables', 'main.umkm_payables'
        }:
            return redirect(url_for('main.umkm_dashboard'))
        if session.get('role') == 'umkm':
            umkm_access = _umkm_access_is_valid(session['user_id'])
            if umkm_access is None:
                session.clear()
                flash('Akses UMKM tidak dapat diverifikasi. Silakan coba kembali.', 'danger')
                return redirect(url_for('main.login'))
            if not umkm_access:
                session.clear()
                flash('Masa aktif akun UMKM sudah berakhir atau akses dinonaktifkan.', 'danger')
                return redirect(url_for('main.login'))
        if session.get('role') == 'admin' and not _admin_access_is_valid(session['user_id']):
            session.clear()
            flash('Akses admin sudah dinonaktifkan atau masa aktifnya telah berakhir.', 'danger')
            return redirect(url_for('main.login'))
        if session.get('role') == 'kasir' and not _cashier_access_is_valid(session['user_id']):
            session.clear()
            flash('Akun kasir sudah dinonaktifkan. Hubungi admin toko.', 'danger')
            return redirect(url_for('main.login'))
        required_permissions = _permissions_for_request(request.endpoint, request.method)
        if required_permissions and not any(
            _role_has_permission(session.get('role'), permission, session.get('user_id'))
            for permission in required_permissions
        ):
            abort(403, description='Permission untuk tindakan ini tidak tersedia.')
        return f(*args, **kwargs)
    return decorated_function


@main_bp.after_request
def clear_navigation_reset(response):
    if session.get('navigation_reset') and response.status_code < 300:
        session.pop('navigation_reset', None)
    return response

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or session.get('role') != 'admin':
            flash('Anda tidak memiliki akses ke halaman ini!', 'danger')
            return redirect(url_for('main.dashboard'))
        return f(*args, **kwargs)
    return decorated_function


def _transaction_view_user_id():
    user_id = session.get('user_id')
    if session.get('role') == 'admin':
        return get_account_owner_id(user_id)
    return user_id


def web_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or session.get('role') != 'web_admin':
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify(success=False, message='Sesi Super Admin sudah berakhir atau akses tidak tersedia. Masuk kembali lalu coba lagi.'), 403
            flash('Anda tidak memiliki akses ke halaman ini!', 'danger')
            return redirect(url_for('main.dashboard'))
        return f(*args, **kwargs)
    return decorated_function


def umkm_required(f):
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if session.get('role') != 'umkm':
            flash(
                'Pembukuan UMKM adalah aplikasi terpisah. Masuk dengan akun Pembukuan UMKM untuk mengaksesnya.',
                'warning'
            )
            if session.get('role') == 'admin':
                return redirect(url_for('main.admin_umkm_accounts'))
            return redirect(url_for('main.dashboard'))
        g.umkm_data_owner_id = session['user_id']
        return f(*args, **kwargs)
    return decorated_function


def _umkm_data_owner_id():
    """Return the bookkeeping owner for the signed-in UMKM user."""
    return getattr(g, 'umkm_data_owner_id', session.get('user_id'))

@main_bp.route('/')
def index():
    if 'user_id' in session:
        if session.get('role') == 'umkm':
            return redirect(url_for('main.umkm_dashboard'))
        return redirect(url_for('main.dashboard'))
    testimonials = []
    connection = get_db_connection()
    if connection:
        cursor = connection.cursor(dictionary=True)
        try:
            cursor.execute('''CREATE TABLE IF NOT EXISTS testimonials (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                business_name VARCHAR(120) NOT NULL,
                story TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_testimonials_created (created_at)
            )''')
            cursor.execute('SELECT id,name,business_name,story,created_at FROM testimonials ORDER BY created_at DESC, id DESC LIMIT 30')
            testimonials = cursor.fetchall()
        except Error:
            current_app.logger.exception('Unable to load user stories')
        finally:
            cursor.close()
            connection.close()
    return render_template('index.html', testimonials=testimonials)


@main_bp.route('/manifest.json')
def pwa_manifest():
    response = send_from_directory(
        current_app.static_folder,
        'manifest.json',
        mimetype='application/manifest+json',
    )
    response.headers['Cache-Control'] = 'no-cache'
    return response


@main_bp.route('/service-worker.js')
def pwa_service_worker():
    response = send_from_directory(
        current_app.static_folder,
        'service-worker.js',
        mimetype='application/javascript',
    )
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response


@main_bp.route('/panduan-admin')
def admin_guide():
    docs_directory = os.path.join(os.path.dirname(current_app.root_path), 'docs')
    return send_from_directory(
        docs_directory,
        'Panduan_Admin_SICATATIN.pdf',
        mimetype='application/pdf',
        as_attachment=False,
    )


@main_bp.route('/app-entry')
def pwa_start():
    if session.get('user_id'):
        next_url = (
            url_for('main.umkm_dashboard')
            if session.get('role') == 'umkm'
            else url_for('main.dashboard')
        )
    else:
        next_url = url_for('main.login', app=1)
    return redirect(next_url)


@main_bp.route('/testimonials', methods=['POST'])
def submit_testimonial():
    name = request.form.get('name', '').strip()
    business = request.form.get('business', '').strip()
    story = request.form.get('story', '').strip()
    consent = request.form.get('consent') == '1'
    if not name or len(name) > 100 or not business or len(business) > 120 or len(story) < 15 or len(story) > 1000 or not consent:
        return jsonify(success=False, message='Lengkapi nama, nama usaha, cerita (minimal 15 karakter), dan persetujuan.'), 400

    # Limit public submissions per browser session to reduce accidental spam.
    now = time.time()
    previous = session.get('last_testimonial_submission', 0)
    if now - previous < 60:
        return jsonify(success=False, message='Tunggu sebentar sebelum mengirim cerita lagi.'), 429

    connection = get_db_connection()
    if not connection:
        return jsonify(success=False, message='Cerita belum tersimpan karena database tidak dapat dihubungi. Coba lagi sebentar.'), 503
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute('''CREATE TABLE IF NOT EXISTS testimonials (
            id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            business_name VARCHAR(120) NOT NULL,
            story TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_testimonials_created (created_at)
        )''')
        cursor.execute('INSERT INTO testimonials (name,business_name,story) VALUES (%s,%s,%s)', (name, business, story))
        connection.commit()
        session['last_testimonial_submission'] = now
        result = {'id': cursor.lastrowid, 'name': name, 'business_name': business, 'story': story}
        response = jsonify(success=True, message='Cerita berhasil dikirim dan sekarang tampil di halaman ini.', testimonial=result)
        response.headers['Cache-Control'] = 'no-store, private'
        return response
    except Error:
        connection.rollback()
        current_app.logger.exception('Unable to save user story')
        return jsonify(success=False, message='Cerita belum berhasil disimpan. Silakan coba lagi.'), 500
    finally:
        cursor.close()
        connection.close()

@main_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        if session.get('user_id'):
            if session.get('role') == 'umkm':
                return redirect(url_for('main.umkm_dashboard'))
            return redirect(url_for('main.dashboard'))
        response = make_response(render_template('pwa_login.html'))
        response.headers['Cache-Control'] = 'no-store, private'
        return response

    username = request.form.get('username')
    password = request.form.get('password')
    login_error = None
    app_login = request.args.get('app') == '1'
    client_ip = request.remote_addr or 'unknown'
    if _login_throttled(client_ip):
        if app_login:
            return render_template('pwa_login.html', login_error='Terlalu banyak percobaan masuk. Coba lagi dalam 10 menit.')
        return render_template('index.html', login_error='Terlalu banyak percobaan masuk. Coba lagi dalam 10 menit.')
        
    connection = get_db_connection()
    if connection:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()
        if user:
            valid_password, upgrade_password = verify_password(user.get('password'), password)
            if not valid_password:
                user = None
                upgrade_password = False
        else:
            upgrade_password = False
        cursor.close()
        connection.close()
            
        if user:
            # Enforce activation and active period for Admin accounts
            if user.get('role') == 'admin':
                now = datetime.now()
                is_active = int(user.get('is_active') or 0)
                active_from = user.get('active_from')
                active_until = user.get('active_until')

                def normalize_datetime(value):
                    if not value:
                        return None
                    if isinstance(value, datetime):
                        return value
                    try:
                        return datetime.fromisoformat(str(value))
                    except Exception:
                        pass
                    try:
                        return datetime.strptime(str(value), '%Y-%m-%d %H:%M:%S')
                    except Exception:
                        pass
                    try:
                        return datetime.strptime(str(value), '%Y-%m-%d %H:%M')
                    except Exception:
                        return None

                active_from = normalize_datetime(active_from)
                active_until = normalize_datetime(active_until)

                if is_active != 1:
                    login_error = 'Akun belum diaktifkan oleh pemilik website. Hubungi pemilik untuk aktivasi.'
                elif active_from and now < active_from:
                    login_error = 'Akun belum aktif. Tanggal mulai penggunaan: ' + active_from.strftime('%Y-%m-%d %H:%M:%S')
                elif active_until and now > active_until:
                    try:
                        subscription = get_subscription_for_owner(user['id'])
                    except (Error, RuntimeError):
                        current_app.logger.exception(
                            'Status langganan tidak dapat diverifikasi saat login.'
                        )
                        login_error = 'Status langganan tidak dapat diverifikasi. Coba kembali.'
                    else:
                        if not subscription_is_locked(subscription):
                            login_error = 'Masa aktif akun telah berakhir. Hubungi pemilik untuk perpanjangan.'

            if user.get('role') == 'umkm' and user.get('pos_owner_id') is not None:
                umkm_access = _umkm_access_is_valid(user['id'])
                if umkm_access is None:
                    login_error = 'Status akses akun UMKM tidak dapat diverifikasi. Coba kembali.'
                elif not umkm_access:
                    login_error = 'Masa aktif akun UMKM sudah berakhir. Hubungi admin.'
            elif (
                user.get('role') == 'umkm'
                and int(user.get('umkm_access_managed') or 0) == 1
            ):
                active_from = _parse_access_datetime(user.get('active_from'))
                active_until = _parse_access_datetime(user.get('active_until'))
                now = datetime.now()
                if int(user.get('is_active') or 0) != 1:
                    login_error = 'Akun UMKM belum diaktifkan. Hubungi admin setelah pembayaran.'
                elif active_from and now < active_from:
                    login_error = 'Masa aktif akun UMKM belum dimulai.'
                elif active_until and now > active_until:
                    login_error = 'Masa aktif akun UMKM sudah berakhir. Hubungi admin.'

            if user.get('role') == 'kasir' and int(user.get('is_active') or 0) != 1:
                login_error = 'Akun kasir sedang dinonaktifkan. Hubungi admin toko.'

            if login_error is None:
                _clear_login_failures(client_ip)
                if upgrade_password:
                    try:
                        upgrade_connection = get_db_connection()
                        if upgrade_connection:
                            upgrade_cursor = upgrade_connection.cursor()
                            upgrade_cursor.execute('UPDATE users SET password=%s WHERE id=%s', (hash_password(password), user['id']))
                            upgrade_connection.commit()
                            upgrade_cursor.close()
                            upgrade_connection.close()
                    except Exception:
                        pass
                session.clear()
                session['user_id'] = user['id']
                session['username'] = user['username']
                session['nama_lengkap'] = user['nama_lengkap']
                session['role'] = user['role']
                session['profile_photo'] = user.get('profile_photo')
                session['credentials_change_required'] = bool(
                    user.get('must_change_credentials')
                )
                session['password_change_required'] = len(password or '') < 10
                session['navigation_reset'] = True
                flash(f'Selamat datang, {user["nama_lengkap"]}!', 'success')
                if user.get('role') == 'umkm' and session.get('credentials_change_required'):
                    flash('Sebelum melanjutkan, ubah username dan password akun Pembukuan UMKM Anda.', 'warning')
                    return redirect(url_for('main.umkm_profile'))
                if session.get('credentials_change_required'):
                    flash('Sebelum melanjutkan, ubah username dan password akun Anda.', 'warning')
                    return redirect(url_for('main.profile'))
                if user.get('role') == 'umkm':
                    return redirect(url_for('main.umkm_dashboard'))
                if session.get('password_change_required'):
                    flash('Demi keamanan, buat password baru minimal 10 karakter sebelum melanjutkan.', 'warning')
                    return redirect(url_for('main.profile'))
                return redirect(url_for('main.dashboard'))
            else:
                _note_login_failure(client_ip)
        else:
            login_error = 'Username atau password salah!'
            _note_login_failure(client_ip)
    else:
        login_error = 'Gagal terhubung ke database!'

    if app_login:
        return render_template('pwa_login.html', login_error=login_error)
    return render_template('index.html', login_error=login_error)


@main_bp.route('/subscription-locked')
def subscription_locked():
    if not session.get('user_id'):
        return redirect(url_for('main.login'))
    if session.get('role') != 'admin':
        if session.get('role') == 'umkm':
            return redirect(url_for('main.umkm_dashboard'))
        return redirect(url_for('main.dashboard'))

    connection = get_db_connection()
    if not connection:
        abort(503, description='Informasi langganan tidak dapat dimuat. Coba kembali.')
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT s.owner_id, s.whatsapp_phone, s.started_on, s.due_on,
                      s.amount, s.payment_status, s.period_days,
                      u.nama_lengkap AS customer_name,
                      COALESCE(NULLIF(st.nama_toko, ''), u.nama_lengkap) AS store_name
               FROM subscriptions s
               JOIN users u ON u.id=s.owner_id AND u.role='admin'
               LEFT JOIN settings st ON st.owner_id=s.owner_id
               WHERE s.owner_id=%s AND u.deleted_at IS NULL""",
            (session['user_id'],)
        )
        subscription = cursor.fetchone()
    finally:
        cursor.close()
        connection.close()

    if not subscription or not subscription_is_locked(subscription):
        return redirect(url_for('main.dashboard'))
    response = make_response(render_template(
        'subscription_locked.html',
        subscription=subscription,
        state=subscription_state(subscription),
        due_on_text=format_indonesian_date(subscription['due_on']),
        amount_text=format_subscription_amount(subscription['amount']),
        whatsapp_payment_link=build_subscription_payment_link(
            current_app.config['SUBSCRIPTION_ADMIN_WHATSAPP'],
            subscription['customer_name'],
            subscription['store_name'],
            subscription['due_on'],
            subscription['amount'],
        ),
        payment_instructions=current_app.config['SUBSCRIPTION_PAYMENT_INSTRUCTIONS'],
    ))
    response.headers['Cache-Control'] = 'no-store, private'
    return response

@main_bp.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('main.index'))

@main_bp.route('/dashboard')
@login_required
def dashboard():
    if session.get('role') == 'web_admin':
        return redirect(url_for('main.admin_web'))
    current_user_id = session.get('user_id')
    owner_id = get_account_owner_id(current_user_id)
    store_settings = get_store_settings(owner_id)
    data = get_dashboard_data(
        user_id=_transaction_view_user_id(),
        inventory_user_id=owner_id,
        low_stock_threshold=int(store_settings.get('low_stock_threshold', 10))
    )
    return render_template('dashboard.html', data=data)


@main_bp.route('/admin/pembukuan-umkm', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_umkm_accounts():
    """Create and list the single UMKM bookkeeping account for this POS store."""
    pos_owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat diakses.', 'danger')
        return render_template('admin_umkm_accounts.html', account=None)

    cursor = connection.cursor(dictionary=True)
    account = None
    try:
        if request.method == 'POST' and request.form.get('action') == 'reset_password':
            try:
                cursor.execute(
                    """SELECT u.id,u.username,u.nama_lengkap,u.pos_owner_id,
                              s.nama_toko AS nama_usaha,s.email,s.telepon,s.alamat
                       FROM users u LEFT JOIN settings s ON s.owner_id=u.id
                       WHERE u.role='umkm' AND u.pos_owner_id=%s LIMIT 1 FOR UPDATE""",
                    (pos_owner_id,)
                )
                account = cursor.fetchone()
                if account:
                    initial_password = secrets.token_urlsafe(12)
                    cursor.execute(
                        """UPDATE users
                           SET password=%s, must_change_credentials=1
                           WHERE id=%s AND role='umkm' AND pos_owner_id=%s""",
                        (hash_password(initial_password), account['id'], pos_owner_id)
                    )
                    if cursor.rowcount != 1:
                        connection.rollback()
                        account = None
                        flash('Password akun tidak berhasil direset. Muat ulang halaman lalu coba kembali.', 'danger')
                    else:
                        connection.commit()
                        account['initial_password'] = initial_password
                        flash('Password akun berhasil direset. Simpan password sementara ini dan berikan kepada pemilik usaha.', 'success')
                else:
                    flash('Akun Pembukuan UMKM untuk toko ini tidak ditemukan.', 'warning')
            except Error:
                connection.rollback()
                current_app.logger.exception('Reset password akun Pembukuan UMKM gagal.')
                account = None
                flash('Password akun gagal direset. Silakan coba kembali.', 'danger')

        if request.method == 'POST':
            if request.form.get('action') != 'reset_password':
                store_name = request.form.get('store_name', '').strip()
                owner_name = request.form.get('owner_name', '').strip()
                email = request.form.get('email', '').strip()
                phone = request.form.get('phone', '').strip()
                address = request.form.get('address', '').strip()
                if (not store_name or len(store_name) > 200 or not owner_name
                        or len(owner_name) > 100 or not email or len(email) > 100
                        or not phone or len(phone) > 50 or len(address) > 65535):
                    flash('Lengkapi data dengan benar. Nama usaha maksimal 200, nama pemilik 100, email 100, dan telepon 50 karakter.', 'danger')
                else:
                    try:
                        validated_email = validate_reminder_email(email)
                    except ValueError:
                        validated_email = None
                    if not validated_email:
                        flash('Format email tidak valid.', 'danger')
                    else:
                        try:
                            cursor.execute(
                                """SELECT u.id,u.username,u.nama_lengkap,u.pos_owner_id,
                                          s.nama_toko AS nama_usaha,s.email,s.telepon,s.alamat
                                   FROM users u LEFT JOIN settings s ON s.owner_id=u.id
                                   WHERE u.role='umkm' AND u.pos_owner_id=%s LIMIT 1 FOR UPDATE""",
                                (pos_owner_id,)
                            )
                            account = cursor.fetchone()
                            if account:
                                flash('Akun Pembukuan UMKM untuk toko ini sudah pernah dibuat.', 'warning')
                            else:
                                username = f"pembukuan_{pos_owner_id}_{secrets.token_hex(3)}"
                                initial_password = secrets.token_urlsafe(12)
                                cursor.execute(
                                    """INSERT INTO users
                                       (username,password,nama_lengkap,role,owner_id,pos_owner_id,
                                        is_active,umkm_access_managed,must_change_credentials)
                                       VALUES (%s,%s,%s,'umkm',NULL,%s,1,0,1)""",
                                    (username, hash_password(initial_password), owner_name, pos_owner_id)
                                )
                                account_id = cursor.lastrowid
                                cursor.execute('UPDATE users SET owner_id=%s WHERE id=%s', (account_id, account_id))
                                cursor.execute(
                                    """INSERT INTO settings (owner_id,nama_toko,alamat,telepon,email)
                                       VALUES (%s,%s,%s,%s,%s)""",
                                    (account_id, store_name, address, phone, validated_email)
                                )
                                seed_chart_accounts(account_id, cursor)
                                cursor.execute(
                                    "UPDATE transaksi t SET t.umkm_owner_id = %s "
                                    "WHERE t.owner_id = %s "
                                    "AND NOT EXISTS ("
                                    "SELECT 1 FROM umkm_pos_journal_links l "
                                    "WHERE l.transaction_id = t.id) "
                                    "AND NOT EXISTS ("
                                    "SELECT 1 FROM umkm_journals j "
                                    "WHERE j.source_type = 'kasir' "
                                    "AND j.source_id = t.id)",
                                    (account_id, pos_owner_id)
                                )
                                connection.commit()
                                account = {
                                    'username': username, 'nama_lengkap': owner_name,
                                    'nama_usaha': store_name, 'email': validated_email,
                                    'telepon': phone, 'alamat': address,
                                    'initial_password': initial_password,
                                }
                                flash('Akun Pembukuan UMKM berhasil dibuat. Simpan kredensial awal berikut; password hanya ditampilkan sekarang.', 'success')
                        except mysql.connector.IntegrityError:
                            connection.rollback()
                            flash('Akun Pembukuan UMKM untuk toko ini sudah ada atau username berbenturan. Muat ulang halaman.', 'warning')
                        except Error:
                            connection.rollback()
                            current_app.logger.exception('Akun Pembukuan UMKM gagal dibuat.')
                            flash('Gagal membuat akun Pembukuan UMKM. Coba kembali.', 'danger')

        if not account:
            cursor.execute(
                """SELECT u.id,u.username,u.nama_lengkap,s.nama_toko AS nama_usaha,
                          s.email,s.telepon,s.alamat
                   FROM users u LEFT JOIN settings s ON s.owner_id=u.id
                   WHERE u.role='umkm' AND u.pos_owner_id=%s LIMIT 1""",
                (pos_owner_id,)
            )
            account = cursor.fetchone()
        return render_template('admin_umkm_accounts.html', account=account)
    finally:
        cursor.close()
        connection.close()


@main_bp.route('/umkm')
@main_bp.route('/umkm/')
@umkm_required
def umkm_dashboard():
    owner_id = _umkm_data_owner_id()
    # Close any past POS day before the dashboard totals are calculated.
    try:
        sync_auto_pos_closings(owner_id)
    except Exception:
        current_app.logger.exception('Sinkronisasi jurnal kasir otomatis gagal.')
    today = datetime.now().date()
    year_start = today.replace(month=1, day=1)
    all_lines = get_journal_lines(owner_id, end_date=today)
    period_lines = [line for line in all_lines if line['journal_date'] >= year_start]
    balances = account_totals(all_lines)
    period_balances = account_totals(period_lines)
    income = sum((_statement_balance(item) for item in period_balances if item['account_type'] == 'pendapatan'), Decimal('0'))
    expenses = sum((_statement_balance(item) for item in period_balances if item['account_type'] == 'beban'), Decimal('0'))
    cash = sum(
        (item['balance'] for item in balances if item['account_code'] in {'11001', '11002'}),
        Decimal('0')
    )
    return render_template(
        'umkm_dashboard.html',
        accounts=len(get_accounts(owner_id)),
        journal_count=len({line['journal_id'] for line in all_lines}),
        cash=cash,
        income=income,
        expenses=expenses,
        profit=income - expenses,
        recent_journals=_group_journals(all_lines)[-8:][::-1],
    )


@main_bp.route('/umkm/kasir')
@umkm_required
def umkm_cashier_sales():
    """Read-only view of POS sales belonging to this bookkeeping identity."""
    owner_id = _umkm_data_owner_id()
    start_date = request.args.get('start_date', '').strip()
    end_date = request.args.get('end_date', '').strip()
    search = request.args.get('q', '').strip()[:80]
    detail_id = request.args.get('detail', '').strip()
    try:
        for value in (start_date, end_date):
            if value:
                datetime.strptime(value, '%Y-%m-%d')
    except ValueError:
        flash('Format tanggal filter tidak valid.', 'warning')
        return redirect(url_for('main.umkm_cashier_sales'))

    connection = get_db_connection()
    if not connection:
        flash('Transaksi kasir tidak dapat dimuat.', 'danger')
        return redirect(url_for('main.umkm_dashboard'))
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT pos_owner_id FROM users WHERE id=%s AND role='umkm'", (owner_id,))
        identity = cursor.fetchone() or {}
        pos_owner_id = identity.get('pos_owner_id') or owner_id
        where = ['t.owner_id = %s']
        params = [pos_owner_id]
        if start_date:
            where.append('t.created_at >= %s')
            params.append(f'{start_date} 00:00:00')
        if end_date:
            where.append('t.created_at < DATE_ADD(%s, INTERVAL 1 DAY)')
            params.append(end_date)
        if search:
            where.append('(t.kode_transaksi LIKE %s OR t.nama_kasir LIKE %s)')
            params.extend([f'%{search}%', f'%{search}%'])
        cursor.execute(f"""
            SELECT t.id, t.kode_transaksi, t.created_at, t.nama_kasir, t.total,
                   t.metode_pembayaran, t.status, t.nama_pelanggan,
                   COUNT(dt.id) AS jumlah_baris,
                   COALESCE(SUM(dt.jumlah), 0) AS jumlah_produk,
                   COALESCE(SUM(dt.diskon_nominal), 0) AS diskon
            FROM transaksi t
            LEFT JOIN detail_transaksi dt ON dt.transaksi_id = t.id
            WHERE {' AND '.join(where)}
            GROUP BY t.id
            ORDER BY t.created_at DESC, t.id DESC
            LIMIT 200
        """, tuple(params))
        sales = cursor.fetchall()
        detail = None
        if detail_id.isdecimal() and int(detail_id) > 0:
            cursor.execute("""
                SELECT id, kode_transaksi, created_at, nama_kasir, total,
                       metode_pembayaran, status, jumlah_bayar, kembalian, nama_pelanggan
                FROM transaksi WHERE id = %s AND owner_id = %s
            """, (int(detail_id), pos_owner_id))
            detail = cursor.fetchone()
            if detail:
                cursor.execute("""
                    SELECT b.nama_barang, b.kode_barang, dt.jumlah,
                           dt.harga_saat_transaksi, dt.diskon_nominal, dt.subtotal
                    FROM detail_transaksi dt
                    LEFT JOIN barang b ON b.id = dt.barang_id
                    WHERE dt.transaksi_id = %s ORDER BY dt.id
                """, (detail['id'],))
                detail['items'] = cursor.fetchall()
        return render_template(
            'umkm_cashier.html', sales=sales, detail=detail,
            start_date=start_date, end_date=end_date, search=search
        )
    except Error:
        current_app.logger.exception('Aktivitas kasir UMKM gagal dimuat.')
        flash('Transaksi kasir tidak dapat dimuat.', 'danger')
        return redirect(url_for('main.umkm_dashboard'))
    finally:
        connection.close()


@main_bp.route('/umkm/akun-saya', methods=['GET', 'POST'])
@umkm_required
def umkm_profile():
    connection = get_db_connection()
    if not connection:
        flash('Data akun tidak dapat dimuat. Silakan coba kembali.', 'danger')
        return redirect(url_for('main.umkm_dashboard'))
    uploaded_photo_path = None
    try:
        cursor = connection.cursor(dictionary=True)
        if request.method == 'POST':
            if request.form.get('remove_profile_photo') == '1':
                cursor.execute(
                    "SELECT profile_photo FROM users WHERE id = %s AND role = 'umkm' FOR UPDATE",
                    (session['user_id'],)
                )
                account = cursor.fetchone()
                if not account:
                    session.clear()
                    flash('Akun UMKM tidak ditemukan. Silakan masuk kembali.', 'danger')
                    return redirect(url_for('main.login'))
                cursor.execute(
                    "UPDATE users SET profile_photo = NULL WHERE id = %s AND role = 'umkm'",
                    (session['user_id'],)
                )
                connection.commit()
                session.pop('profile_photo', None)
                removed = _remove_owned_upload(
                    account.get('profile_photo'),
                    f'umkm_{session["user_id"]}_'
                )
                if removed:
                    flash('Foto profil berhasil dihapus.', 'success')
                else:
                    flash(
                        'Foto profil sudah dilepas dari akun, tetapi file gambar tidak dapat dihapus.',
                        'warning'
                    )
                return redirect(url_for('main.umkm_profile'))

            username = request.form.get('username', '').strip()
            nama_lengkap = request.form.get('nama_lengkap', '').strip()
            nama_usaha = request.form.get('nama_usaha', '').strip()
            telepon = request.form.get('telepon', '').strip()
            email = request.form.get('email', '').strip()
            alamat = request.form.get('alamat', '').strip()
            password = request.form.get('new_password', '')
            if (
                not username or len(username) > 50
                or not nama_lengkap or len(nama_lengkap) > 100
                or not nama_usaha or len(nama_usaha) > 200
                or len(telepon) > 50 or len(email) > 100
                or (password and len(password) < 10) or len(password) > 255
            ):
                flash('Lengkapi data akun dengan batas panjang yang sesuai.', 'danger')
                return redirect(url_for('main.umkm_profile'))
            if session.get('credentials_change_required') and not password:
                flash('Akun baru wajib mengganti password sebelum menggunakan pembukuan UMKM.', 'danger')
                return redirect(url_for('main.umkm_profile'))

            uploaded_file = request.files.get('profile_photo')
            profile_photo = None
            if uploaded_file and uploaded_file.filename:
                safe_name = secure_filename(uploaded_file.filename)
                extension = os.path.splitext(safe_name)[1].lower()
                if extension not in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}:
                    flash('Foto profil harus berformat PNG, JPG, JPEG, GIF, atau WEBP.', 'danger')
                    return redirect(url_for('main.umkm_profile'))
                uploaded_file.stream.seek(0, os.SEEK_END)
                if uploaded_file.stream.tell() > 5 * 1024 * 1024:
                    flash('Ukuran foto profil maksimal 5 MB.', 'danger')
                    return redirect(url_for('main.umkm_profile'))
                uploaded_file.stream.seek(0)
                profile_photo = f'umkm_{session["user_id"]}_{uuid.uuid4().hex}{extension}'
                uploaded_photo_path = os.path.join(
                    os.path.dirname(os.path.dirname(__file__)),
                    'static', 'uploads', profile_photo
                )

            cursor.execute(
                "SELECT id FROM users WHERE id = %s AND role = 'umkm' FOR UPDATE",
                (session['user_id'],)
            )
            if not cursor.fetchone():
                session.clear()
                flash('Akun UMKM tidak ditemukan. Silakan masuk kembali.', 'danger')
                return redirect(url_for('main.login'))

            cursor.execute(
                """UPDATE users
                   SET username = %s, nama_lengkap = %s,
                       password = COALESCE(%s, password),
                       profile_photo = COALESCE(%s, profile_photo)
                   WHERE id = %s AND role = 'umkm'""",
                (username, nama_lengkap, hash_password(password) if password else None, profile_photo, session['user_id'])
            )
            if password:
                cursor.execute(
                    "UPDATE users SET must_change_credentials=0 "
                    "WHERE id=%s AND role='umkm'",
                    (session['user_id'],)
                )
            cursor.execute("""
                INSERT INTO settings (owner_id, nama_toko, alamat, telepon, email)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    nama_toko = VALUES(nama_toko),
                    alamat = VALUES(alamat),
                    telepon = VALUES(telepon),
                    email = VALUES(email)
            """, (session['user_id'], nama_usaha, alamat, telepon, email))
            pass
            if uploaded_file and profile_photo:
                os.makedirs(os.path.dirname(uploaded_photo_path), exist_ok=True)
                uploaded_file.save(uploaded_photo_path)
            connection.commit()
            session['username'] = username
            session['nama_lengkap'] = nama_lengkap
            session.pop('password_change_required', None)
            session.pop('credentials_change_required', None)
            if profile_photo:
                session['profile_photo'] = profile_photo
            flash('Informasi akun berhasil diperbarui.', 'success')
            return redirect(url_for('main.umkm_profile'))

        cursor.execute(
            """SELECT u.username, u.nama_lengkap, u.role, u.created_at, u.profile_photo,
                      COALESCE(s.nama_toko, u.nama_lengkap) AS nama_usaha,
                      s.alamat, s.telepon, s.email
               FROM users u
               LEFT JOIN settings s ON s.owner_id = u.id
               WHERE u.id = %s AND u.role = 'umkm'""",
            (session['user_id'],)
        )
        user = cursor.fetchone()
        if not user:
            session.clear()
            flash('Akun UMKM tidak ditemukan. Silakan masuk kembali.', 'danger')
            return redirect(url_for('main.login'))
        return render_template('umkm_profile.html', user=user)
    except mysql.connector.IntegrityError:
        connection.rollback()
        if uploaded_photo_path and os.path.exists(uploaded_photo_path):
            os.remove(uploaded_photo_path)
        flash('Username sudah digunakan. Gunakan username lain.', 'danger')
        return redirect(url_for('main.umkm_profile'))
    except (Error, OSError):
        connection.rollback()
        if uploaded_photo_path and os.path.exists(uploaded_photo_path):
            os.remove(uploaded_photo_path)
        flash(
            'Perubahan akun gagal disimpan. Silakan coba kembali.'
            if request.method == 'POST'
            else 'Data akun gagal dimuat. Silakan coba kembali.',
            'danger'
        )
        return redirect(url_for('main.umkm_dashboard'))
    finally:
        connection.close()


def _group_journals(lines):
    journals = {}
    for line in lines:
        journal_id = line['journal_id']
        if journal_id not in journals:
            journals[journal_id] = {
                'id': journal_id,
                'journal_date': line['journal_date'],
                'reference': line['reference'],
                'description': line['description'],
                'journal_type': line['journal_type'],
                'cash_flow_category': line['cash_flow_category'],
                'source_type': line.get('source_type', 'manual'),
                'source_id': line.get('source_id'),
                'debit': Decimal('0'),
                'credit': Decimal('0'),
                'lines': [],
            }
        journals[journal_id]['debit'] += Decimal(str(line['debit'] or 0))
        journals[journal_id]['credit'] += Decimal(str(line['credit'] or 0))
        journals[journal_id]['lines'].append(line)
    return list(journals.values())


@main_bp.route('/umkm/akun', methods=['GET', 'POST'])
@umkm_required
def umkm_accounts():
    owner_id = _umkm_data_owner_id()
    if request.method == 'POST':
        code = request.form.get('account_code', '').strip()
        name = request.form.get('account_name', '').strip()
        account_type = request.form.get('account_type', '')
        normal_balance = request.form.get('normal_balance', '')
        if not code or not name or account_type not in {'aset', 'kewajiban', 'ekuitas', 'pendapatan', 'beban'} or normal_balance not in {'debit', 'kredit'}:
            flash('Lengkapi kode, nama, jenis akun, dan saldo normal dengan benar.', 'danger')
        else:
            connection = get_db_connection()
            if not connection:
                flash('Database pembukuan tidak dapat diakses.', 'danger')
            else:
                try:
                    cursor = connection.cursor()
                    cursor.execute("""
                        INSERT INTO umkm_accounts
                            (owner_id, account_code, account_name, account_type, normal_balance)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (owner_id, code, name, account_type, normal_balance))
                    connection.commit()
                    flash('Akun berhasil ditambahkan.', 'success')
                except mysql.connector.IntegrityError:
                    connection.rollback()
                    flash('Kode akun sudah digunakan. Gunakan kode yang berbeda.', 'danger')
                except Error:
                    connection.rollback()
                    flash('Akun gagal disimpan. Coba kembali.', 'danger')
                finally:
                    connection.close()
        return redirect(url_for('main.umkm_accounts'))
    return render_template('umkm_accounts.html', accounts=get_accounts(owner_id))


@main_bp.route('/umkm/neraca-awal', methods=['GET', 'POST'])
@umkm_required
def umkm_opening_balance():
    owner_id = _umkm_data_owner_id()
    accounts = get_accounts(owner_id)
    balance_sheet_accounts = [
        account for account in accounts
        if account['account_type'] in {'aset', 'kewajiban', 'ekuitas'}
    ]
    opening_lines = [
        {'account_id': '', 'debit': '', 'credit': ''} for _ in range(6)
    ]
    opening_description = 'Pencatatan neraca awal'
    journal_date = datetime.now().date().isoformat()
    connection = get_db_connection()
    if not connection:
        flash('Database pembukuan tidak dapat diakses.', 'danger')
        return redirect(url_for('main.umkm_dashboard'))
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, journal_date, reference, description
            FROM umkm_journals
            WHERE owner_id = %s AND journal_type = 'saldo_awal'
            ORDER BY id
            LIMIT 1
        """, (owner_id,))
        opening_journal = cursor.fetchone()
        if opening_journal:
            cursor.execute("""
                SELECT a.account_code, a.account_name, l.debit, l.credit
                FROM umkm_journal_lines l
                JOIN umkm_accounts a ON a.id = l.account_id
                WHERE l.journal_id = %s
                ORDER BY a.account_code
            """, (opening_journal['id'],))
            opening_lines = cursor.fetchall()
        elif request.method == 'POST':
            opening_description = request.form.get('description', '').strip()
            opening_lines = [
                {'account_id': account_id, 'debit': debit, 'credit': credit}
                for account_id, debit, credit in zip(
                    request.form.getlist('account_id'),
                    request.form.getlist('debit'),
                    request.form.getlist('credit')
                )
            ]
            try:
                journal_date = datetime.strptime(
                    request.form.get('journal_date', ''), '%Y-%m-%d'
                ).date().isoformat()
                if not opening_description:
                    raise ValueError('Keterangan neraca awal wajib diisi.')
                if not opening_lines or len(opening_lines) > 30:
                    raise ValueError('Neraca awal harus memiliki 2 sampai 30 baris akun.')
                lines = []
                for line in opening_lines:
                    if not line['account_id']:
                        if line['debit'] or line['credit']:
                            raise ValueError('Pilih akun untuk setiap baris yang memiliki nominal.')
                        continue
                    lines.append({
                        'account_id': line['account_id'],
                        'debit': line['debit'] or '0',
                        'credit': line['credit'] or '0',
                    })
                cursor_for_posting = connection.cursor(dictionary=True)
                try:
                    _journal_id, created = post_opening_balance_journal(
                        cursor_for_posting, owner_id, journal_date, lines,
                        opening_description
                    )
                finally:
                    cursor_for_posting.close()
                if not created:
                    connection.rollback()
                    flash('Neraca awal sudah pernah dicatat dan tidak dapat dibuat ulang.', 'warning')
                    return redirect(url_for('main.umkm_opening_balance'))
                connection.commit()
                flash('Neraca awal berhasil dicatat dan masuk ke jurnal, buku besar, serta laporan keuangan.', 'success')
                return redirect(url_for('main.umkm_opening_balance'))
            except (ValueError, RuntimeError) as error:
                connection.rollback()
                flash(str(error), 'danger')
            except Error:
                connection.rollback()
                current_app.logger.exception('Neraca awal gagal dicatat.')
                flash('Neraca awal gagal dicatat. Silakan coba kembali.', 'danger')
    except Error:
        connection.rollback()
        current_app.logger.exception('Data neraca awal gagal dimuat.')
        flash('Data neraca awal gagal dimuat.', 'danger')
        opening_journal = None
    finally:
        connection.close()

    return render_template(
        'umkm_opening_balance.html',
        accounts=balance_sheet_accounts,
        opening_journal=opening_journal,
        opening_lines=opening_lines,
        journal_date=journal_date,
        opening_description=opening_description,
    )


@main_bp.route('/umkm/jurnal', methods=['GET', 'POST'])
@umkm_required
def umkm_journals():
    owner_id = _umkm_data_owner_id()
    accounts = get_accounts(owner_id)
    journal_accounts = [
        account for account in accounts
        if account['account_code'] not in {'11003', '21001'}
    ]
    journal_rows = []
    pending_pos_days = []
    today_pos_summary = None
    detail_journal_requested = request.args.get('detail_journal', '').strip()
    detail_journal_data = None
    if request.method == 'GET':
        # Only past days are auto-closed. Today's sales stay visible here so
        # they can be reviewed and closed manually when the cashier is done.
        try:
            sync_auto_pos_closings(owner_id)
        except Exception:
            current_app.logger.exception('Sinkronisasi jurnal kasir otomatis gagal.')
        try:
            pending_pos_days = get_pending_pos_days(owner_id)
        except Exception:
            current_app.logger.exception('Daftar penjualan kasir yang belum dijurnal gagal dimuat.')
        try:
            today_pos_summary = get_pos_day_summary(owner_id, jakarta_today())
        except Exception:
            current_app.logger.exception('Ringkasan jurnal kasir hari ini gagal dimuat.')
        if detail_journal_requested:
            try:
                detail_journal_data = get_pos_journal_detail(
                    owner_id, detail_journal_requested
                )
            except Exception:
                current_app.logger.exception('Detail jurnal kasir gagal dimuat.')
    if request.method == 'POST':
        delete_journal_id = request.form.get('delete_journal_id')
        if delete_journal_id:
            connection = get_db_connection()
            if not connection:
                flash('Database pembukuan tidak dapat diakses.', 'danger')
                return redirect(url_for('main.umkm_journals'))
            try:
                cursor = connection.cursor()
                cursor.execute(
                    """DELETE FROM umkm_journals
                       WHERE id = %s AND owner_id = %s AND source_type = 'manual'""",
                    (delete_journal_id, owner_id)
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    flash(
                        'Jurnal tidak ditemukan atau dikelola melalui menu pembantu '
                        'sehingga tidak dapat dihapus dari sini.',
                        'danger'
                    )
                else:
                    connection.commit()
                    flash('Jurnal berhasil dihapus.', 'umkm_toast_success')
            except Error:
                connection.rollback()
                flash('Jurnal gagal dihapus. Coba kembali.', 'danger')
            finally:
                connection.close()
            return redirect(url_for('main.umkm_journals'))

        journal_rows = [
            {'account_id': account_id, 'debit': debit, 'credit': credit}
            for account_id, debit, credit in zip(
                request.form.getlist('account_id'),
                request.form.getlist('debit'),
                request.form.getlist('credit')
            )
        ]
        try:
            journal_date = datetime.strptime(request.form.get('journal_date', ''), '%Y-%m-%d').date()
            description = request.form.get('description', '').strip()
            journal_type = request.form.get('journal_type', 'umum')
            flow_category = request.form.get('cash_flow_category', 'operasional')
            journal_id = request.form.get('journal_id', '').strip()
            if journal_id and (not journal_id.isdecimal() or int(journal_id) < 1):
                flash('Jurnal yang akan diedit tidak valid.', 'danger')
                return redirect(url_for('main.umkm_journals'))
            if not description:
                raise ValueError('Keterangan jurnal wajib diisi.')
            if journal_type not in {'saldo_awal', 'umum', 'penyesuaian'}:
                raise ValueError('Jenis jurnal tidak valid.')
            if journal_type == 'saldo_awal' and not journal_id:
                raise ValueError('Gunakan menu Neraca Awal agar saldo awal hanya dicatat satu kali.')
            if flow_category not in {'operasional', 'investasi', 'pendanaan', 'nonkas'}:
                raise ValueError('Kategori arus kas tidak valid.')
            raw_lines = zip(
                request.form.getlist('account_id'),
                request.form.getlist('debit'),
                request.form.getlist('credit')
            )
            lines = []
            for account_id, debit_value, credit_value in raw_lines:
                if not account_id:
                    continue
                try:
                    debit = Decimal(debit_value or '0').quantize(Decimal('0.01'))
                    credit = Decimal(credit_value or '0').quantize(Decimal('0.01'))
                except InvalidOperation as error:
                    raise ValueError('Nilai debit dan kredit harus berupa angka yang valid.') from error
                lines.append({'account_id': account_id, 'debit': debit, 'credit': credit})
            lines = validate_journal_lines(lines)
            account_ids = {line['account_id'] for line in lines}
            valid_ids = {account['id'] for account in accounts}
            if not account_ids.issubset(valid_ids):
                raise ValueError('Salah satu akun tidak ditemukan atau sudah tidak aktif.')
            control_account_ids = {
                account['id'] for account in accounts
                if account['account_code'] in {'11003', '21001'}
            }
            if account_ids.intersection(control_account_ids):
                raise ValueError(
                    'Akun Piutang Usaha dan Utang Dagang harus dicatat melalui '
                    'menu Piutang atau Hutang agar saldo pihak tetap sesuai.'
                )

            connection = get_db_connection()
            if not connection:
                raise RuntimeError('Database pembukuan tidak dapat diakses.')
            try:
                cursor = connection.cursor(dictionary=True)
                journal_values = (
                    journal_date, request.form.get('reference', '').strip() or None,
                    description, journal_type, flow_category
                )
                if journal_id:
                    journal_id = int(journal_id)
                    cursor.execute(
                        """SELECT id, source_type, journal_type FROM umkm_journals
                           WHERE id = %s AND owner_id = %s""",
                        (journal_id, owner_id)
                    )
                    existing_journal = cursor.fetchone()
                    if not existing_journal:
                        connection.rollback()
                        flash('Jurnal tidak ditemukan atau bukan milik akun ini.', 'danger')
                        return redirect(url_for('main.umkm_journals'))
                    if existing_journal.get('source_type', 'manual') != 'manual':
                        connection.rollback()
                        flash(
                            'Jurnal dari menu Piutang atau Hutang hanya dapat diubah '
                            'melalui menu pembantu.',
                            'danger'
                        )
                        return redirect(url_for('main.umkm_journals'))
                    if (
                        journal_type == 'saldo_awal'
                        and existing_journal.get('journal_type') != 'saldo_awal'
                    ):
                        connection.rollback()
                        flash(
                            'Gunakan menu Neraca Awal untuk pencatatan saldo awal.',
                            'danger'
                        )
                        return redirect(url_for('main.umkm_journals'))
                    cursor.execute("""
                        UPDATE umkm_journals
                        SET journal_date = %s, reference = %s, description = %s,
                            journal_type = %s, cash_flow_category = %s
                        WHERE id = %s AND owner_id = %s
                    """, (*journal_values, journal_id, owner_id))
                    cursor.execute(
                        "DELETE FROM umkm_journal_lines WHERE journal_id = %s",
                        (journal_id,)
                    )
                else:
                    cursor.execute("""
                        INSERT INTO umkm_journals
                            (owner_id, journal_date, reference, description, journal_type, cash_flow_category)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (owner_id, *journal_values))
                    journal_id = cursor.lastrowid
                cursor.executemany("""
                    INSERT INTO umkm_journal_lines (journal_id, account_id, debit, credit)
                    VALUES (%s, %s, %s, %s)
                """, [
                    (journal_id, line['account_id'], line['debit'], line['credit'])
                    for line in lines
                ])
                connection.commit()
            except Error as error:
                connection.rollback()
                raise RuntimeError('Jurnal gagal disimpan. Periksa data dan coba kembali.') from error
            finally:
                connection.close()
            flash(
                'Jurnal berhasil diperbarui.' if request.form.get('journal_id')
                else 'Jurnal berhasil disimpan dan dibukukan.',
                'success'
            )
            return redirect(url_for('main.umkm_journals'))
        except (ValueError, RuntimeError) as error:
            flash(str(error), 'danger')

    journals = _group_journals(get_journal_lines(owner_id))[-50:][::-1]
    editing_id = request.args.get('edit') or request.form.get('journal_id')
    editing_journal = next(
        (journal for journal in journals if str(journal['id']) == str(editing_id)),
        None
    ) if editing_id else None
    if editing_id and not editing_journal and request.method == 'GET':
        flash('Jurnal tidak ditemukan atau bukan milik akun ini.', 'danger')
        return redirect(url_for('main.umkm_journals'))
    if editing_journal and not journal_rows:
        journal_rows = [
            {
                'account_id': line['account_id'],
                'debit': line['debit'] if line['debit'] else '',
                'credit': line['credit'] if line['credit'] else '',
            }
            for line in editing_journal['lines']
        ]
    return render_template(
        'umkm_journals.html', accounts=accounts, journal_accounts=journal_accounts,
        journals=journals,
        journal_rows=journal_rows, editing_journal=editing_journal,
        pending_pos_days=pending_pos_days,
        today_pos_summary=today_pos_summary,
        detail_journal_data=detail_journal_data,
        detail_journal_requested=detail_journal_requested,
    )


@main_bp.route('/umkm/penutupan-harian', methods=['POST'])
@main_bp.route('/umkm/jurnal/tutup-harian', methods=['POST'])
@umkm_required
def umkm_close_pos_day():
    owner_id = _umkm_data_owner_id()
    closing_date = request.form.get('closing_date', '').strip() or None
    try:
        result = close_pos_day(
            owner_id, closing_date, closed_by=session.get('user_id')
        )
        if result and result.get('closed'):
            flash(
                'Jurnal harian kasir '
                f"{result['closing_date']} berhasil dibuat "
                f"({result['transaction_count']} transaksi, "
                f"total Rp {result['net_total']:,.0f}).",
                'success'
            )
        else:
            flash(
                'Tidak ada transaksi selesai yang perlu ditutup pada tanggal tersebut.',
                'warning'
            )
    except (ValueError, RuntimeError) as error:
        flash(str(error), 'danger')
    return redirect(url_for('main.umkm_journals'))


def _umkm_subledger_page(party_type):
    owner_id = _umkm_data_owner_id()
    is_receivable = party_type == 'customer'
    title = 'Piutang' if is_receivable else 'Hutang'
    endpoint = 'main.umkm_receivables' if is_receivable else 'main.umkm_payables'
    accounts = get_accounts(owner_id)
    invoice_accounts = [
        account for account in accounts
        if (
            (
                account['account_type'] == 'pendapatan'
                and account['normal_balance'] == 'kredit'
            )
            if is_receivable
            else (
                account['account_type'] in {'aset', 'beban'}
                and account['normal_balance'] == 'debit'
                and account['account_code'] not in {'11001', '11002', '11003', '21001'}
            )
        )
    ]
    cash_accounts = [
        account for account in accounts
        if account['account_code'] in {'11001', '11002'}
    ]

    if request.method == 'POST':
        transaction_type = request.form.get('transaction_type', '')
        try:
            entry_date = datetime.strptime(
                request.form.get('entry_date', ''), '%Y-%m-%d'
            ).date()
            post_subledger_transaction(
                owner_id=owner_id,
                party_type=party_type,
                transaction_type=transaction_type,
                party_name=request.form.get('party_name', '').strip(),
                entry_date=entry_date,
                reference=request.form.get('reference', '').strip() or None,
                description=request.form.get('description', '').strip(),
                amount=request.form.get('amount', ''),
                account_id=request.form.get('account_id', ''),
                cash_flow_category=request.form.get(
                    'cash_flow_category', 'operasional'
                ),
            )
            flash(
                f'Transaksi {title.lower()} berhasil dicatat dan jurnal umum diperbarui.',
                'success'
            )
            return redirect(url_for(endpoint))
        except ValueError as error:
            flash(str(error), 'danger')
        except RuntimeError as error:
            flash(str(error), 'danger')

    subledger = get_subledger_data(owner_id, party_type)
    return render_template(
        'umkm_subledger.html',
        title=title,
        party_type=party_type,
        is_receivable=is_receivable,
        endpoint=endpoint,
        accounts=accounts,
        invoice_accounts=invoice_accounts,
        cash_accounts=cash_accounts,
        parties=subledger['parties'],
        entries=subledger['entries'],
        total_balance=subledger['total_balance'],
        today=datetime.now().date().isoformat(),
    )


@main_bp.route('/umkm/piutang', methods=['GET', 'POST'])
@umkm_required
def umkm_receivables():
    return _umkm_subledger_page('customer')


@main_bp.route('/umkm/hutang', methods=['GET', 'POST'])
@umkm_required
def umkm_payables():
    return _umkm_subledger_page('supplier')


@main_bp.route('/umkm/buku-besar')
@umkm_required
def umkm_ledger():
    owner_id = _umkm_data_owner_id()
    today = datetime.now().date()
    start_date = request.args.get('start_date') or today.replace(month=1, day=1).isoformat()
    end_date = request.args.get('end_date') or today.isoformat()
    try:
        start_date = datetime.strptime(start_date, '%Y-%m-%d').date().isoformat()
        end_date = datetime.strptime(end_date, '%Y-%m-%d').date().isoformat()
    except ValueError:
        flash('Tanggal periode tidak valid.', 'danger')
        start_date = today.replace(month=1, day=1).isoformat()
        end_date = today.isoformat()
    if start_date > end_date:
        flash('Tanggal mulai tidak boleh melewati tanggal akhir.', 'danger')
        start_date = today.replace(month=1, day=1).isoformat()
        end_date = today.isoformat()
    account_id = request.args.get('account_id', type=int)
    accounts = get_accounts(owner_id)
    selected_account = next((account for account in accounts if account['id'] == account_id), None)
    if account_id and not selected_account:
        flash('Akun yang dipilih tidak ditemukan.', 'danger')
        account_id = None
    all_lines = get_journal_lines(owner_id, end_date=end_date)
    lines = [
        line for line in all_lines
        if start_date <= str(line['journal_date']) <= end_date
    ]
    if account_id:
        lines = [line for line in lines if line['account_id'] == account_id]
        opening_lines = [
            line for line in all_lines
            if line['account_id'] == account_id and str(line['journal_date']) < start_date
        ]
        if selected_account['normal_balance'] == 'debit':
            opening_balance = sum(
                (Decimal(str(line['debit'] or 0)) - Decimal(str(line['credit'] or 0)) for line in opening_lines),
                Decimal('0')
            )
        else:
            opening_balance = sum(
                (Decimal(str(line['credit'] or 0)) - Decimal(str(line['debit'] or 0)) for line in opening_lines),
                Decimal('0')
            )
        balance = opening_balance
        for line in lines:
            movement = Decimal(str(line['debit'] or 0)) - Decimal(str(line['credit'] or 0))
            if selected_account['normal_balance'] == 'kredit':
                movement = -movement
            balance += movement
            line['running_balance'] = balance
    else:
        opening_balance = None
    return render_template(
        'umkm_ledger.html', accounts=accounts, lines=lines,
        account_id=account_id, selected_account=selected_account,
        opening_balance=opening_balance, start_date=start_date, end_date=end_date
    )


def _umkm_report_period():
    today = datetime.now().date()
    start_date = request.args.get('start_date') or today.replace(month=1, day=1).isoformat()
    end_date = request.args.get('end_date') or today.isoformat()
    try:
        start_date = datetime.strptime(start_date, '%Y-%m-%d').date().isoformat()
        end_date = datetime.strptime(end_date, '%Y-%m-%d').date().isoformat()
    except ValueError:
        flash('Tanggal periode tidak valid.', 'danger')
        start_date = today.replace(month=1, day=1).isoformat()
        end_date = today.isoformat()
    if start_date > end_date:
        flash('Tanggal mulai tidak boleh melewati tanggal akhir.', 'danger')
        start_date = today.replace(month=1, day=1).isoformat()
        end_date = today.isoformat()
    return start_date, end_date


@main_bp.route('/umkm/laporan')
@umkm_required
def umkm_reports():
    start_date, end_date = _umkm_report_period()
    reports = get_financial_reports(_umkm_data_owner_id(), start_date, end_date)
    return render_template(
        'umkm_reports.html', reports=reports,
        start_date=start_date, end_date=end_date
    )


@main_bp.route('/umkm/laporan/pdf')
@umkm_required
def umkm_reports_pdf():
    start_date, end_date = _umkm_report_period()
    return export_umkm_report_pdf(
        _umkm_data_owner_id(), start_date, end_date,
        prepared_by=session.get('nama_lengkap')
    )


@main_bp.route('/umkm/laporan/excel')
@umkm_required
def umkm_reports_excel():
    start_date, end_date = _umkm_report_period()
    return export_umkm_report_excel(
        _umkm_data_owner_id(), start_date, end_date,
        prepared_by=session.get('nama_lengkap')
    )


@main_bp.route('/transaksi', methods=['GET', 'POST'])
@login_required
def transaksi():
    owner_id = get_account_owner_id(session.get('user_id'))
    
    if request.method == 'POST':
        # Handle add to cart via AJAX
        data = request.get_json() or {}
        
        barang_id = data.get('barang_id')
        try:
            jumlah = int(data.get('jumlah', 1))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'Jumlah barang tidak valid.'}), 400
        
        if barang_id is None:
            return jsonify({'success': False, 'message': 'ID barang tidak diberikan.'})
        
        barang = get_barang_by_id(barang_id, user_id=owner_id)
        if barang:
            stok = int(barang.get('stok') or 0)
            cart = session.get('cart', [])
            cart_item = next((item for item in cart if str(item['id']) == str(barang_id)), None)
            requested_quantity = (int(cart_item['jumlah']) if cart_item else 0) + jumlah
            if stok <= 0:
                return jsonify({
                    'success': False,
                    'message': f"Stok {barang['nama_barang']} habis. Segera isi kembali sebelum menambahkan ke keranjang."
                }), 409
            if jumlah <= 0 or requested_quantity > stok:
                return jsonify({
                    'success': False,
                    'message': f"Stok {barang['nama_barang']} tidak mencukupi. Stok tersedia: {stok}."
                }), 409

            if cart_item:
                cart_item['jumlah'] = requested_quantity
                cart_item['stok'] = stok
                cart_item.update(calculate_cart_item_totals(cart_item))
                cart_item.update(_apply_saved_member_discount(cart_item))
            else:
                new_item = {
                    'id': barang['id'],
                    'kode_barang': barang['kode_barang'],
                    'nama_barang': barang['nama_barang'],
                    'harga_jual': float(barang['harga_jual']),
                    'jumlah': jumlah,
                    'stok': stok,
                    'diskon_tipe': 'none',
                    'diskon_nilai': 0,
                    'diskon_sumber': 'none',
                }
                cart.append(_apply_saved_member_discount(new_item))
            
            session['cart'] = cart
            session.modified = True
            return jsonify({'success': True, 'cart': cart})

        return jsonify({'success': False, 'message': 'Barang tidak ditemukan atau gagal terhubung ke database.'})
    
    # Clear cart for new transaction
    if request.method == 'GET' and request.args.get('clear_cart'):
        session.pop('cart', None)
        session.pop('cart_member_id', None)
        session.pop('cart_member_discount_percent', None)
        session.pop('cart_member_name', None)
        session.modified = True
    
    barang_list = get_all_barang(user_id=owner_id)
    cart = [
        calculate_cart_item_totals(item) for item in session.get('cart', [])
    ]
    session['cart'] = cart
    session.modified = True
    return render_template(
        'transaksi.html', barang_list=barang_list, cart=cart,
        cart_member_id=session.get('cart_member_id'),
        cart_member_name=session.get('cart_member_name', '')
    )

@main_bp.route('/update-cart', methods=['POST'])
@login_required
def update_cart():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'message': 'Data keranjang tidak valid.'}), 400
    action = data.get('action')
    cart = session.get('cart', [])

    if action == 'member_discount':
        try:
            member_id = int(data.get('member_id'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'Data member tidak valid.'}), 400
        member = get_member_by_id(
            member_id, get_account_owner_id(session.get('user_id')), active_only=True
        )
        if not member:
            return jsonify({
                'success': False,
                'message': 'Member tidak ditemukan atau sudah tidak aktif.',
            }), 404
        discount_percent = float(member.get('diskon_persen') or 0)
        session['cart_member_id'] = member_id
        session['cart_member_discount_percent'] = discount_percent
        session['cart_member_name'] = member['nama']
        cart = [
            _apply_member_discount_to_item(item, discount_percent)
            for item in cart
        ]
    elif action == 'clear_member_discount':
        _clear_member_discounts(cart)
        session.pop('cart_member_id', None)
        session.pop('cart_member_discount_percent', None)
        session.pop('cart_member_name', None)
    else:
        try:
            barang_id = int(data.get('barang_id'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'ID barang tidak valid.'}), 400
    
        if action == 'update':
            try:
                jumlah = max(1, int(data.get('jumlah', 1)))
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'Jumlah barang tidak valid.'}), 400
            for item in cart:
                if str(item['id']) == str(barang_id):
                    barang = get_barang_by_id(barang_id, user_id=get_account_owner_id(session.get('user_id')))
                    if not barang:
                        return jsonify({'success': False, 'message': 'Barang tidak ditemukan.'}), 404
                    stok = int(barang.get('stok') or 0)
                    current_quantity = int(item['jumlah'])
                    if jumlah > stok and jumlah > current_quantity:
                        if stok <= 0:
                            return jsonify({
                                'success': False,
                                'message': f"Stok {barang['nama_barang']} habis. Segera isi kembali."
                            }), 409
                        return jsonify({
                            'success': False,
                            'message': f"Stok {barang['nama_barang']} tidak mencukupi. Stok tersedia: {stok}."
                        }), 409
                    item['jumlah'] = jumlah
                    item['stok'] = stok
                    item.update(calculate_cart_item_totals(item))
                    item.update(_apply_saved_member_discount(item))
                    break
        elif action == 'remove':
            cart = [item for item in cart if str(item['id']) != str(barang_id)]
        elif action == 'discount':
            item = next((entry for entry in cart if str(entry['id']) == str(barang_id)), None)
            if not item:
                return jsonify({'success': False, 'message': 'Barang tidak ditemukan di keranjang.'}), 404
            discount_type = data.get('diskon_tipe')
            if not isinstance(discount_type, str) or discount_type not in {
                'nominal', 'persen'
            }:
                return jsonify({'success': False, 'message': 'Jenis diskon tidak valid.'}), 400
            previous_source = item.get('diskon_sumber')
            item.update({
                'diskon_tipe': discount_type,
                'diskon_nilai': data.get('diskon_nilai'),
                'diskon_sumber': 'manual',
            })
            try:
                item.update(calculate_cart_item_totals(item))
            except ValueError as error:
                return jsonify({'success': False, 'message': str(error)}), 400
            if item['diskon_nilai'] == 0 and previous_source != 'member':
                item['diskon_sumber'] = 'none'
                item.update(calculate_cart_item_totals(item))
        elif action == 'clear_discount':
            item = next((entry for entry in cart if str(entry['id']) == str(barang_id)), None)
            if not item:
                return jsonify({'success': False, 'message': 'Barang tidak ditemukan di keranjang.'}), 404
            source = 'manual' if item.get('diskon_sumber') == 'member' else 'none'
            item.update({
                'diskon_tipe': 'none',
                'diskon_nilai': 0,
                'diskon_sumber': source,
            })
            item.update(calculate_cart_item_totals(item))
        else:
            return jsonify({'success': False, 'message': 'Aksi keranjang tidak valid.'}), 400

    cart = [calculate_cart_item_totals(item) for item in cart]
    session['cart'] = cart
    session.modified = True
    total = sum(item['subtotal'] for item in cart)
    return jsonify({'success': True, 'cart': cart, 'total': total})

@main_bp.route('/checkout', methods=['POST'])
@login_required
def checkout():
    owner_id = get_account_owner_id(session['user_id'])
    return_to = 'scanner' if request.form.get('return_to') == 'scanner' else 'transaksi'
    checkout_page = url_for(f'main.{return_to}')
    if 'cart' not in session or not session['cart']:
        flash('Keranjang belanja kosong!', 'warning')
        return redirect(checkout_page)
    
    metode_pembayaran = request.form.get('metode_pembayaran')
    try:
        jumlah_bayar = parse_indonesian_number(request.form.get('jumlah_bayar', 0))
    except (TypeError, ValueError):
        flash('Jumlah pembayaran tidak valid!', 'danger')
        return redirect(checkout_page)
    nama_pelanggan = request.form.get('nama_pelanggan', '').strip() or None

    cart = [
        calculate_cart_item_totals(item) for item in session.get('cart', [])
    ]
    member_id = None
    submitted_member_id = request.form.get('member_id', '').strip()
    stored_member_id = session.get('cart_member_id')
    stored_member_name = str(session.get('cart_member_name') or '').strip()
    if not submitted_member_id and stored_member_id and (
        not nama_pelanggan
        or nama_pelanggan.casefold() == stored_member_name.casefold()
    ):
        submitted_member_id = str(stored_member_id)
    if submitted_member_id:
        try:
            member_id = int(submitted_member_id)
        except ValueError:
            flash('Data member tidak valid.', 'danger')
            return redirect(checkout_page)
        member = get_member_by_id(member_id, get_account_owner_id(session['user_id']), active_only=True)
        if not member:
            flash('Member tidak ditemukan atau sudah tidak aktif. Periksa nama pelanggan.', 'warning')
            return redirect(checkout_page)
        nama_pelanggan = member['nama']
        member_discount_percent = float(member.get('diskon_persen') or 0)
        session['cart_member_id'] = member_id
        session['cart_member_discount_percent'] = member_discount_percent
        session['cart_member_name'] = member['nama']
        cart = [
            _apply_member_discount_to_item(item, member_discount_percent)
            for item in cart
        ]
    else:
        session.pop('cart_member_id', None)
        session.pop('cart_member_discount_percent', None)
        session.pop('cart_member_name', None)
        _clear_member_discounts(cart)

    total = round(sum(float(item['subtotal']) for item in cart), 2)
    session['cart'] = cart
    session.modified = True
    
    if jumlah_bayar < total:
        flash('Jumlah pembayaran kurang!', 'danger')
        return redirect(checkout_page)
    
    kembalian = jumlah_bayar - total

    shift_id: Optional[int] = None
    if session.get('role') in {'admin', 'kasir'}:
        try:
            active_shift = get_open_cash_shift(session['user_id'], owner_id)
        except RuntimeError as error:
            flash(str(error), 'danger')
            return redirect(checkout_page)
        if session.get('role') == 'kasir' and not active_shift:
            flash('Buka shift kasir terlebih dahulu sebelum melakukan transaksi.', 'warning')
            return redirect(url_for('main.kas_shift'))
        if active_shift:
            shift_id = int(active_shift['id'])

    try:
        stock_settings = get_store_settings(owner_id)
        low_stock_threshold = int(stock_settings.get('low_stock_threshold', 10))
    except (Error, TypeError, ValueError):
        current_app.logger.exception('Pengaturan stok gagal dimuat sebelum checkout.')
        flash('Pengaturan stok tidak dapat dibaca. Transaksi belum diproses.', 'danger')
        return redirect(checkout_page)
    
    kode_transaksi = generate_transaction_code()
    
    # Save transaction
    result = save_transaksi(
        kode_transaksi, session['user_id'], total, metode_pembayaran, jumlah_bayar,
        kembalian, cart, nama_pelanggan=nama_pelanggan, member_id=member_id,
        shift_id=shift_id, actor_role=session.get('role')
    )
    
    if result:
        low_stock_products = []
        connection = get_db_connection()
        if connection:
            cursor = connection.cursor(dictionary=True)
            product_ids = [item['id'] for item in cart]
            placeholders = ', '.join(['%s'] * len(product_ids))
            cursor.execute(f"""
                SELECT id, nama_barang, stok
                FROM barang
                WHERE user_id = %s AND id IN ({placeholders})
            """, (owner_id, *product_ids))
            products_by_id = {
                product['id']: product for product in cursor.fetchall()
            }
            for item in cart:
                product = products_by_id.get(int(item['id']))
                if not product:
                    continue
                current_stock = int(product.get('stok') or 0)
                previous_stock = current_stock + int(item['jumlah'])
                if crossed_low_stock_threshold(
                    previous_stock, current_stock, low_stock_threshold
                ):
                    low_stock_products.append({
                        'nama_barang': product['nama_barang'],
                        'stok': current_stock,
                    })
            cursor.close()
            connection.close()
        
        session.pop('cart', None)
        session.pop('cart_member_id', None)
        session.pop('cart_member_discount_percent', None)
        session.pop('cart_member_name', None)
        session.modified = True
        
        flash(f'Transaksi berhasil! Kode: {kode_transaksi}, Kembalian: Rp {kembalian:,.0f}', 'success')
        _send_low_stock_alert(stock_settings, low_stock_products)
        return redirect(url_for('main.cetak_struk', kode=kode_transaksi))
    else:
        flash('Gagal menyimpan transaksi!', 'danger')
        return redirect(checkout_page)

@main_bp.route('/cetak-struk/<kode>')
@login_required
def cetak_struk(kode):
    transaction = get_transaction_detail(kode, user_id=_transaction_view_user_id())
    if not transaction:
        flash('Transaksi tidak ditemukan!', 'danger')
        return redirect(url_for('main.dashboard'))
    
    owner_id = get_account_owner_id(session.get('user_id'))
    settings_data = get_store_settings(owner_id)
    
    return render_template('struk.html', transaction=transaction, settings=settings_data)


@main_bp.route('/admin-web', methods=['GET', 'POST'])
@login_required
@web_admin_required
def admin_web():
    # Super Admin control panel and account access management.
    connection = get_db_connection()
    stats = {
        'users': 0, 'admins': 0, 'super_admins': 0, 'active': 0,
        'inactive': 0, 'roles': 0, 'permissions': len(ROUTE_PERMISSIONS),
        'database_online': bool(connection)
    }
    users = []
    umkm_users = []

    if connection:
        cursor = connection.cursor(dictionary=True)

        # Ensure user access columns exist (migrations)
        try:
            cursor.execute("SHOW COLUMNS FROM users LIKE 'active_from'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE users ADD COLUMN active_from DATETIME DEFAULT NULL")
        except Exception:
            pass
        try:
            cursor.execute("SHOW COLUMNS FROM users LIKE 'active_until'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE users ADD COLUMN active_until DATETIME DEFAULT NULL")
        except Exception:
            pass
        try:
            cursor.execute("SHOW COLUMNS FROM users LIKE 'duration_days'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE users ADD COLUMN duration_days INT DEFAULT NULL")
        except Exception:
            pass
        try:
            cursor.execute("SHOW COLUMNS FROM users LIKE 'is_active'")
            if cursor.fetchone() is None:
                cursor.execute("ALTER TABLE users ADD COLUMN is_active TINYINT(1) DEFAULT 0")
        except Exception:
            pass
        cursor.execute("SHOW COLUMNS FROM users LIKE 'umkm_access_managed'")
        if cursor.fetchone() is None:
            cursor.execute(
                "ALTER TABLE users ADD COLUMN umkm_access_managed TINYINT(1) NOT NULL DEFAULT 0"
            )
        connection.commit()
        cursor.execute("SELECT id, username, nama_lengkap FROM users WHERE role = 'admin' ORDER BY username")
        pos_owners = cursor.fetchall()

        # handle POST updates from admin web form (individual or bulk)
        if request.method == 'POST':
            link_umkm_id = request.form.get('link_umkm_id', '').strip()
            if link_umkm_id:
                raw_pos_owner = request.form.get('pos_owner_id', '').strip()
                try:
                    if not link_umkm_id.isdecimal():
                        raise ValueError
                    linked_owner_id = int(raw_pos_owner) if raw_pos_owner else None
                    if linked_owner_id is not None:
                        cursor.execute("SELECT id FROM users WHERE id=%s AND role='admin'", (linked_owner_id,))
                        if not cursor.fetchone():
                            raise ValueError
                        cursor.execute(
                            "SELECT id FROM users WHERE role='umkm' AND pos_owner_id=%s AND id<>%s LIMIT 1",
                            (linked_owner_id, int(link_umkm_id))
                        )
                        if cursor.fetchone():
                            raise ValueError
                    cursor.execute(
                        "UPDATE users SET pos_owner_id=%s WHERE id=%s AND role='umkm'",
                        (linked_owner_id, int(link_umkm_id))
                    )
                    if cursor.rowcount != 1:
                        raise ValueError
                    if linked_owner_id is not None:
                        cursor.execute(
                            "UPDATE transaksi t SET t.umkm_owner_id = %s "
                            "WHERE t.owner_id = %s "
                            "AND NOT EXISTS ("
                            "SELECT 1 FROM umkm_pos_journal_links l "
                            "WHERE l.transaction_id = t.id) "
                            "AND NOT EXISTS ("
                            "SELECT 1 FROM umkm_journals j "
                            "WHERE j.source_type = 'kasir' "
                            "AND j.source_id = t.id)",
                            (int(link_umkm_id), linked_owner_id)
                        )
                    connection.commit()
                    flash('Tautan akun POS dan Pembukuan berhasil diperbarui.', 'success')
                except ValueError:
                    connection.rollback()
                    flash('Pilih akun UMKM dan pemilik POS yang valid. Satu toko POS hanya dapat ditautkan ke satu akun pembukuan.', 'danger')
                except Error:
                    connection.rollback()
                    flash('Tautan akun gagal disimpan.', 'danger')
                cursor.close()
                connection.close()
                return redirect(url_for('main.admin_web'))
            # Create admin via Admin Web
            if request.form.get('create_admin'):
                uname = request.form.get('username', '').strip()
                pwd = request.form.get('password', '')
                nama = request.form.get('nama_lengkap', '').strip()
                created_account = None
                if not uname or len(uname) > 50 or not nama or len(nama) > 100 or not pwd or len(pwd) < 10 or len(pwd) > 255:
                    flash('Isi username dan nama dengan benar. Password awal minimal 10 karakter.', 'danger')
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                        response = jsonify(success=False, message='Isi username dan nama dengan benar. Password awal minimal 10 karakter.')
                        response.status_code = 400
                        response.headers['Cache-Control'] = 'no-store, private'
                        cursor.close()
                        connection.close()
                        return response
                    cursor.close()
                    connection.close()
                    return redirect(url_for('main.admin_web'))
                try:
                    # use helper to add user scoped to current owner admin
                    added = add_user(uname, pwd, nama, 'admin', owner_id=session.get('user_id'))
                    if added:
                        # ensure account starts inactive
                        try:
                            cursor.execute("UPDATE users SET is_active=0, active_from=NULL, active_until=NULL, duration_days=NULL WHERE username=%s", (uname,))
                            pass
                            connection.commit()
                        except Exception:
                            pass
                        created_account = {
                            'username': uname,
                            'password': pwd,
                            'nama_lengkap': nama,
                            'role': 'admin',
                            'active': False,
                            'login_url': request.url_root.rstrip('/'),
                        }
                        flash('Admin baru berhasil dibuat. Akun dalam keadaan non-aktif.', 'success')
                    else:
                        flash('Gagal membuat admin baru.', 'danger')
                except Exception as e:
                    flash('Gagal membuat admin: ' + str(e), 'danger')
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    if created_account:
                        response = jsonify(success=True, account=created_account)
                        response.headers['Cache-Control'] = 'no-store, private'
                        cursor.close()
                        connection.close()
                        return response
                    messages = get_flashed_messages(with_categories=True)
                    response = jsonify(success=False, message=messages[-1][1] if messages else 'Admin gagal dibuat.')
                    response.status_code = 400
                    response.headers['Cache-Control'] = 'no-store, private'
                    cursor.close()
                    connection.close()
                    return response
                # after handling create_admin, reload list
                try:
                    cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE role = 'admin' ORDER BY id DESC")
                    users = cursor.fetchall()
                    cursor.execute("""SELECT u.id, u.username, u.nama_lengkap,
                                             u.active_from, u.active_until, u.duration_days,
                                              u.is_active, u.umkm_access_managed, u.pos_owner_id, u.created_at,
                                             COALESCE(s.nama_toko, u.nama_lengkap) AS nama_usaha
                                      FROM users u LEFT JOIN settings s ON s.owner_id = u.id
                                      WHERE u.role = 'umkm' ORDER BY u.id DESC""")
                    umkm_users = cursor.fetchall()
                except Exception:
                    users = []
                    umkm_users = []
                cursor.close()
                connection.close()
                return render_template(
                    'admin_web.html', stats=stats, users=users, umkm_users=umkm_users, pos_owners=pos_owners
                )

            if request.form.get('create_umkm'):
                username = request.form.get('umkm_username', '').strip()
                password = request.form.get('umkm_password', '')
                nama_lengkap = request.form.get('umkm_nama_lengkap', '').strip()
                nama_usaha = request.form.get('umkm_nama_usaha', '').strip()
                if (
                    not username or len(username) > 50
                    or not password or len(password) < 10 or len(password) > 255
                    or not nama_lengkap or len(nama_lengkap) > 100
                    or not nama_usaha or len(nama_usaha) > 200
                ):
                    flash('Lengkapi username, password, nama lengkap, dan nama usaha.', 'danger')
                else:
                    try:
                        cursor.execute("""
                            INSERT INTO users
                                (username, password, nama_lengkap, role, owner_id,
                                 is_active, umkm_access_managed, must_change_credentials)
                            VALUES (%s, %s, %s, 'umkm', NULL, 0, 1, 1)
                        """, (username, hash_password(password), nama_lengkap))
                        owner_id = cursor.lastrowid
                        cursor.execute(
                            "UPDATE users SET owner_id = %s WHERE id = %s",
                            (owner_id, owner_id)
                        )
                        cursor.execute(
                            "INSERT INTO settings (owner_id, nama_toko) VALUES (%s, %s)",
                            (owner_id, nama_usaha)
                        )
                        seed_chart_accounts(owner_id, cursor)
                        pass
                        connection.commit()
                        flash(
                            'Akun UMKM berhasil dibuat dan nonaktif sampai masa akses diaktifkan.',
                            'success'
                        )
                    except mysql.connector.IntegrityError:
                        connection.rollback()
                        flash('Username sudah digunakan. Gunakan username lain.', 'danger')
                    except Error:
                        connection.rollback()
                        flash('Gagal membuat akun UMKM. Coba kembali.', 'danger')

                try:
                    cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE role = 'admin' ORDER BY id DESC")
                    users = cursor.fetchall()
                    cursor.execute("""SELECT u.id, u.username, u.nama_lengkap,
                                             u.active_from, u.active_until, u.duration_days,
                                              u.is_active, u.umkm_access_managed, u.pos_owner_id, u.created_at,
                                             COALESCE(s.nama_toko, u.nama_lengkap) AS nama_usaha
                                      FROM users u LEFT JOIN settings s ON s.owner_id = u.id
                                      WHERE u.role = 'umkm' ORDER BY u.id DESC""")
                    umkm_users = cursor.fetchall()
                except Exception:
                    users = []
                    umkm_users = []
                cursor.close()
                connection.close()
                return render_template(
                    'admin_web.html', stats=stats, users=users, umkm_users=umkm_users, pos_owners=pos_owners
                )

            # Bulk actions
            bulk_action = request.form.get('bulk_action')
            if bulk_action:
                selected = request.form.getlist('selected_users')
                extend_days = int(request.form.get('extend_days') or 0)
                for uid in selected:
                    try:
                        if bulk_action == 'activate':
                            # if extend_days provided, set active_from now and compute active_until
                            if extend_days and extend_days > 0:
                                from datetime import datetime as _dt
                                base = _dt.now()
                                new_until = base + timedelta(days=extend_days)
                                cursor.execute("UPDATE users SET is_active=1, active_from=%s, active_until=%s WHERE id=%s", (base.strftime('%Y-%m-%d %H:%M:%S'), new_until.strftime('%Y-%m-%d %H:%M:%S'), uid))
                                pass
                            else:
                                cursor.execute("UPDATE users SET is_active=1 WHERE id=%s", (uid,))
                                pass
                        elif bulk_action == 'deactivate':
                            cursor.execute("UPDATE users SET is_active=0 WHERE id=%s", (uid,))
                            pass
                        elif bulk_action == 'extend' and extend_days > 0:
                            # extend active_until by extend_days (or set from now if null)
                            cursor.execute("SELECT active_until FROM users WHERE id=%s", (uid,))
                            row = cursor.fetchone()
                            cur_until = row.get('active_until') if row else None
                            from datetime import datetime as _dt
                            base = _dt.now() if not cur_until else cur_until
                            new_until = base + timedelta(days=extend_days)
                            cursor.execute("UPDATE users SET active_until=%s, is_active=1 WHERE id=%s", (new_until.strftime('%Y-%m-%d %H:%M:%S'), uid))
                            pass
                    except Exception:
                        continue
                connection.commit()
                flash('Bulk action berhasil dijalankan.', 'success')
            else:
                # individual update
                user_id = request.form.get('user_id')
                # parse datetime-local values to MySQL DATETIME format
                def parse_dt_local(val):
                    if not val:
                        return None
                    try:
                        s = val.replace('T', ' ')
                        if len(s) == 16:
                            s = s + ':00'
                        # simple validation: attempt to parse
                        datetime.strptime(s, '%Y-%m-%d %H:%M:%S')
                        return s
                    except Exception:
                        return None

                active_from = parse_dt_local(request.form.get('active_from'))
                active_until = parse_dt_local(request.form.get('active_until'))
                duration_days = request.form.get('duration_days') or None
                is_active = 1 if request.form.get('is_active') else 0

                # If activating without an explicit start, use now as active_from
                if is_active == 1 and not active_from:
                    af_dt_obj = datetime.now()
                    active_from = af_dt_obj.strftime('%Y-%m-%d %H:%M:%S')

                # auto-compute active_until if duration_days provided and active_from exists
                if duration_days and active_from:
                    try:
                        af_dt = datetime.strptime(active_from, '%Y-%m-%d %H:%M:%S')
                        au_dt = af_dt + timedelta(days=int(duration_days))
                        active_until = au_dt.strftime('%Y-%m-%d %H:%M:%S')
                    except Exception:
                        active_until = None

                try:
                    if user_id:
                        cursor.execute(
                            """UPDATE users
                               SET active_from=%s, active_until=%s, duration_days=%s,
                                   is_active=%s,
                                   umkm_access_managed = IF(role = 'umkm', 1, umkm_access_managed)
                               WHERE id=%s AND role IN ('admin', 'umkm')""",
                            (active_from, active_until, duration_days, is_active, user_id)
                        )
                        pass
                        connection.commit()
                        flash('Pengaturan akses pengguna diperbarui.', 'success')
                except Exception as e:
                    flash('Gagal memperbarui pengguna: ' + str(e), 'danger')

        # System and access overview (business metrics intentionally excluded).
        try:
            cursor.execute('SELECT COUNT(*) as c FROM users')
            stats['users'] = cursor.fetchone().get('c', 0)
        except Exception:
            pass
        for key, sql in (
            ('admins', "SELECT COUNT(*) c FROM users WHERE role='admin'"),
            ('super_admins', "SELECT COUNT(*) c FROM users WHERE role='web_admin'"),
            ('active', "SELECT COUNT(*) c FROM users WHERE role IN ('web_admin','kasir') OR (is_active=1 AND (active_from IS NULL OR active_from<=NOW()) AND (active_until IS NULL OR active_until>=NOW()))"),
            ('inactive', "SELECT COUNT(*) c FROM users WHERE role NOT IN ('web_admin','kasir') AND (is_active=0 OR (active_from IS NOT NULL AND active_from>NOW()) OR (active_until IS NOT NULL AND active_until<NOW()))"),
            ('roles', 'SELECT COUNT(DISTINCT role) c FROM users'),
        ):
            try:
                cursor.execute(sql)
                stats[key] = cursor.fetchone().get('c', 0)
            except Exception:
                pass
        # fetch users for management table
        try:
            # Only show admin accounts — system manages kasir under Admin
            cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE role = 'admin' ORDER BY id DESC")
            users = cursor.fetchall()
        except Exception:
            users = []

        try:
            cursor.execute("""SELECT u.id, u.username, u.nama_lengkap,
                                     u.active_from, u.active_until, u.duration_days,
                                      u.is_active, u.umkm_access_managed, u.pos_owner_id, u.created_at,
                                     COALESCE(s.nama_toko, u.nama_lengkap) AS nama_usaha
                              FROM users u LEFT JOIN settings s ON s.owner_id = u.id
                              WHERE u.role = 'umkm' ORDER BY u.id DESC""")
            umkm_users = cursor.fetchall()
        except Exception:
            umkm_users = []

        cursor.close()
        connection.close()

    return render_template(
        'admin_web.html', stats=stats, users=users, umkm_users=umkm_users, pos_owners=pos_owners
    )


@main_bp.route('/system-users', methods=['GET', 'POST'])
@login_required
@web_admin_required
def system_users():
    connection = get_db_connection()
    if not connection:
        if request.method == 'POST' and request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            response = jsonify(success=False, message='Database tidak dapat dihubungi. Akun belum dibuat; periksa koneksi MySQL lalu coba lagi.')
            response.status_code = 503
            response.headers['Cache-Control'] = 'no-store, private'
            return response
        flash('Database tidak dapat dihubungi.', 'danger')
        return render_template('system_users.html', users=[], admins=[], filters={}, page=1, pages=1, total=0)
    cursor = connection.cursor(dictionary=True)
    try:
        # Creating an account does not use these access-management columns.
        # Keep the create flow independent from schema migrations so a DB user
        # without ALTER permission can still create accounts.
        is_ajax_create = (
            request.method == 'POST'
            and request.form.get('action') == 'create'
            and request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        )
        if not is_ajax_create:
            for column, definition in (
                ('is_active', 'TINYINT(1) NOT NULL DEFAULT 0'),
                ('active_from', 'DATETIME DEFAULT NULL'),
                ('active_until', 'DATETIME DEFAULT NULL'),
                ('duration_days', 'INT DEFAULT NULL'),
                ('umkm_access_managed', 'TINYINT(1) NOT NULL DEFAULT 0'),
                ('deleted_at', 'DATETIME DEFAULT NULL'),
            ):
                cursor.execute(f"SHOW COLUMNS FROM users LIKE '{column}'")
                if cursor.fetchone() is None:
                    cursor.execute(f'ALTER TABLE users ADD COLUMN {column} {definition}')
        if request.method == 'POST':
            action = request.form.get('action', '')
            created_account = None
            try:
                if action == 'create_customer':
                    store_name = request.form.get('store_name', '').strip()
                    email = validate_reminder_email(request.form.get('email'))
                    phone_input = request.form.get('phone', '').strip()
                    if not store_name or len(store_name) > 100:
                        raise ValueError('Nama pengguna atau nama toko wajib diisi dan maksimal 100 karakter.')
                    if len(email) > 100:
                        raise ValueError('Alamat email maksimal 100 karakter.')
                    if not phone_input or len(phone_input) > 50:
                        raise ValueError('Nomor telepon wajib diisi dengan benar.')
                    phone = normalize_whatsapp_phone(phone_input)

                    started_on = jakarta_today()
                    due_on = started_on + timedelta(days=30)
                    active_from = datetime.combine(started_on, datetime.min.time())
                    active_until = datetime.combine(due_on, datetime.max.time())
                    username = f"customer_{secrets.token_hex(5)}"
                    password = secrets.token_urlsafe(15)

                    cursor.execute(
                        """INSERT INTO users
                               (username,password,nama_lengkap,role,owner_id,
                                active_from,active_until,duration_days,is_active,
                                umkm_access_managed,must_change_credentials)
                           VALUES (%s,%s,%s,'admin',NULL,%s,%s,30,1,0,1)""",
                        (
                            username, hash_password(password), store_name,
                            active_from, active_until,
                        )
                    )
                    account_id = cursor.lastrowid
                    cursor.execute(
                        'UPDATE users SET owner_id=%s WHERE id=%s',
                        (account_id, account_id)
                    )
                    cursor.execute(
                        """INSERT INTO settings (owner_id,nama_toko,telepon,email)
                           VALUES (%s,%s,%s,%s)
                           ON DUPLICATE KEY UPDATE
                               nama_toko=VALUES(nama_toko),
                               telepon=VALUES(telepon),
                               email=VALUES(email)""",
                        (account_id, store_name, phone_input, email)
                    )
                    cursor.execute(
                        """INSERT INTO subscriptions
                               (owner_id,whatsapp_phone,reminder_email,started_on,
                                due_on,amount,payment_status,period_days)
                           VALUES (%s,%s,%s,%s,%s,%s,'paid',30)""",
                        (
                            account_id, phone, email, started_on, due_on,
                            INITIAL_CUSTOMER_SUBSCRIPTION_AMOUNT,
                        )
                    )
                    connection.commit()
                    created_account = {
                        'username': username,
                        'password': password,
                        'nama_lengkap': store_name,
                        'role': 'admin',
                        'nama_usaha': store_name,
                        'active': True,
                        'login_url': request.url_root.rstrip('/'),
                    }
                    flash('Customer berhasil dibuat dengan masa aktif 30 hari.', 'success')
                elif action == 'create':
                    username = request.form.get('username', '').strip()
                    fullname = request.form.get('nama_lengkap', '').strip()
                    password = request.form.get('password', '')
                    role = request.form.get('role', '')
                    owner_id = request.form.get('owner_id') or None
                    business_name = request.form.get('nama_usaha', '').strip()
                    activate_account = 1 if request.form.get('activate') else 0
                    if not username:
                        username = f"{role}_{secrets.token_hex(5)}"
                    if not password:
                        password = secrets.token_urlsafe(15)
                    if (not username or len(username) > 50 or not fullname or len(fullname) > 100
                            or len(password) < 10 or len(password) > 255
                            or role not in {'admin', 'kasir', 'umkm'}
                            or (role == 'umkm' and (not business_name or len(business_name) > 200))):
                        flash('Isi username, nama, role dengan benar dan gunakan password minimal 10 karakter.', 'danger')
                    else:
                        if role == 'kasir':
                            cursor.execute("SELECT id FROM users WHERE id=%s AND role='admin'", (owner_id,))
                            if not cursor.fetchone():
                                flash('Kasir harus dikaitkan ke akun admin toko yang valid.', 'danger')
                                connection.rollback()
                                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                                    response = jsonify(success=False, message='Pilih akun admin toko yang valid untuk kasir.')
                                    response.status_code = 400
                                    response.headers['Cache-Control'] = 'no-store, private'
                                    return response
                                return redirect(url_for('main.system_users'))
                        else:
                            owner_id = None
                        cursor.execute(
                            '''INSERT INTO users
                               (username,password,nama_lengkap,role,owner_id,active_from,is_active,
                                umkm_access_managed,must_change_credentials)
                               VALUES (%s,%s,%s,%s,%s,IF(%s=1,NOW(),NULL),%s,%s,1)''',
                            (username, hash_password(password), fullname, role, owner_id,
                             activate_account, 1 if role == 'kasir' or activate_account else 0,
                             1 if role == 'umkm' else 0)
                        )
                        account_id = cursor.lastrowid
                        if role in {'admin', 'umkm'}:
                            cursor.execute('UPDATE users SET owner_id=%s WHERE id=%s', (account_id, account_id))
                        if role == 'umkm':
                            cursor.execute('INSERT INTO settings (owner_id,nama_toko) VALUES (%s,%s)', (account_id, business_name))
                            seed_chart_accounts(account_id, cursor)
                        pass
                        connection.commit()
                        created_account = {
                            'username': username, 'password': password,
                            'nama_lengkap': fullname, 'role': role,
                            'nama_usaha': business_name if role == 'umkm' else '',
                            'active': bool(activate_account or role == 'kasir'),
                            'login_url': request.url_root.rstrip('/')
                        }
                        flash('Akun berhasil dibuat.', 'success')
                elif action == 'update':
                    account_id = int(request.form.get('user_id', '0'))
                    username = request.form.get('username', '').strip()
                    fullname = request.form.get('nama_lengkap', '').strip()
                    password = request.form.get('password', '')
                    role = request.form.get('role', '')
                    if not username or len(username) > 50 or not fullname or len(fullname) > 100 or role not in {'admin', 'kasir'} or (password and (len(password) < 10 or len(password) > 255)):
                        flash('Data akun tidak valid. Password baru minimal 10 karakter.', 'danger')
                    else:
                        cursor.execute("SELECT id,role FROM users WHERE id=%s AND role IN ('admin','kasir')", (account_id,))
                        existing = cursor.fetchone()
                        if not existing:
                            flash('Akun tidak ditemukan atau tidak dapat dikelola di sini.', 'danger')
                        else:
                            values = [username, fullname, role]
                            query = "UPDATE users SET username=%s,nama_lengkap=%s,role=%s,owner_id=IF(%s='admin',id,owner_id)"
                            values.append(role)
                            if password:
                                query += ',password=%s'
                                values.append(hash_password(password))
                            query += ' WHERE id=%s AND role IN (\'admin\',\'kasir\')'
                            values.append(account_id)
                            cursor.execute(query, tuple(values))
                            pass
                            connection.commit()
                            flash('Akun berhasil diperbarui.', 'success')
                elif action == 'access':
                    account_id = int(request.form.get('user_id', '0'))
                    activate = 1 if request.form.get('is_active') == '1' else 0
                    start_value = request.form.get('active_from', '').strip()
                    start_dt = _parse_access_datetime(start_value) if start_value else None
                    duration_value = request.form.get('duration_days', '').strip()
                    duration_days = None
                    if start_value and not start_dt:
                        flash('Tanggal mulai akses tidak valid.', 'danger')
                    elif duration_value:
                        try:
                            duration_days = int(duration_value)
                            if duration_days < 1 or duration_days > 36500:
                                raise ValueError
                        except ValueError:
                            flash('Durasi akses harus antara 1 sampai 36.500 hari.', 'danger')
                            duration_days = -1
                    if duration_days != -1 and (not start_value or start_dt):
                        if not start_dt and (activate or duration_days):
                            start_dt = datetime.now()
                        try:
                            end_dt = start_dt + timedelta(days=duration_days) if start_dt and duration_days else None
                            now = datetime.now()
                            if activate and duration_days and end_dt and end_dt <= now:
                                start_dt = now
                                end_dt = start_dt + timedelta(days=duration_days)
                        except OverflowError:
                            flash('Tanggal mulai dan durasi akses menghasilkan tanggal yang tidak valid.', 'danger')
                            end_dt = None
                            duration_days = -1
                        if duration_days != -1:
                            cursor.execute(
                                "SELECT role FROM users WHERE id=%s AND role IN ('admin','umkm')",
                                (account_id,)
                            )
                            target = cursor.fetchone()
                        else:
                            target = None
                        if target:
                            cursor.execute(
                                """UPDATE users
                                   SET active_from=%s, active_until=%s, duration_days=%s,
                                       is_active=%s,
                                       umkm_access_managed=IF(role='umkm',1,umkm_access_managed)
                                   WHERE id=%s AND role IN ('admin','umkm')""",
                                (
                                    start_dt.strftime('%Y-%m-%d %H:%M:%S') if start_dt else None,
                                    end_dt.strftime('%Y-%m-%d %H:%M:%S') if end_dt else None,
                                    duration_days, activate, account_id,
                                )
                            )
                            pass
                            connection.commit()
                            flash('Masa akses akun diperbarui.', 'success')
                        elif duration_days != -1:
                            connection.rollback()
                            flash('Masa akses hanya dapat diatur untuk akun Admin dan UMKM.', 'warning')
                elif action == 'subscription_update':
                    account_id = int(request.form.get('user_id', '0'))
                    store_name = request.form.get('store_name', '').strip()
                    notification_key = request.form.get('notification_key', '').strip()
                    try:
                        if not store_name or len(store_name) > 200:
                            raise ValueError('Nama toko wajib diisi dan maksimal 200 karakter.')
                        if not re.fullmatch(r'[A-Za-z0-9_-]{20,80}', notification_key):
                            raise ValueError('Form langganan kedaluwarsa. Muat ulang halaman lalu coba kembali.')
                        reminder_email = validate_reminder_email(
                            request.form.get('reminder_email')
                        )
                        started_on, due_on, amount, period_days, phone = (
                            validate_subscription_details(
                                request.form.get('started_on'),
                                request.form.get('due_on'),
                                request.form.get('amount'),
                                request.form.get('period_days'),
                                request.form.get('whatsapp_phone'),
                            )
                        )
                    except ValueError as error:
                        flash(str(error), 'danger')
                    else:
                        cursor.execute(
                            """SELECT id,nama_lengkap FROM users
                               WHERE id=%s AND role='admin' AND deleted_at IS NULL""",
                            (account_id,)
                        )
                        subscription_owner = cursor.fetchone()
                        if not subscription_owner:
                            flash('Langganan hanya dapat diatur untuk akun Admin toko.', 'warning')
                        else:
                            cursor.execute(
                                'SELECT owner_id FROM subscriptions WHERE owner_id=%s',
                                (account_id,)
                            )
                            was_existing = cursor.fetchone() is not None
                            cursor.execute(
                                """INSERT INTO subscriptions
                                       (owner_id, whatsapp_phone, reminder_email,
                                        started_on, due_on, amount, period_days)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                                   ON DUPLICATE KEY UPDATE
                                       whatsapp_phone=VALUES(whatsapp_phone),
                                       reminder_email=VALUES(reminder_email),
                                       started_on=VALUES(started_on),
                                       due_on=VALUES(due_on),
                                       amount=VALUES(amount),
                                       period_days=VALUES(period_days)""",
                                (
                                    account_id, phone, reminder_email, started_on,
                                    due_on, amount, period_days
                                )
                            )
                            cursor.execute(
                                """INSERT INTO settings (owner_id,nama_toko)
                                   VALUES (%s,%s)
                                   ON DUPLICATE KEY UPDATE nama_toko=VALUES(nama_toko)""",
                                (account_id, store_name)
                            )
                            cursor.execute(
                                """UPDATE users
                                   SET active_from=IF(is_active=1,%s,active_from),
                                       active_until=IF(is_active=1,%s,active_until)
                                   WHERE id=%s AND role='admin'""",
                                (
                                    datetime.combine(started_on, datetime.min.time()),
                                    datetime.combine(due_on, datetime.max.time()),
                                    account_id,
                                )
                            )
                            connection.commit()
                            notification = {
                                'reminder_email': reminder_email,
                                'store_name': store_name,
                                'nama_lengkap': subscription_owner['nama_lengkap'],
                                'started_on': started_on,
                                'due_on': due_on,
                                'amount': amount,
                                'period_days': period_days,
                            }
                            try:
                                notification_status = queue_subscription_notification(
                                    account_id,
                                    due_on,
                                    'subscription_saved',
                                    f'subscription_saved:{notification_key}',
                                    build_subscription_saved_email(
                                        notification, was_existing
                                    ),
                                )
                            except (
                                RuntimeError, ValueError, TypeError,
                                ArithmeticError, KeyError,
                            ) as error:
                                current_app.logger.exception(
                                    'Data langganan tersimpan tetapi email notifikasi gagal dicatat.'
                                )
                                flash(
                                    'Data langganan tersimpan, tetapi notifikasi email tidak '
                                    f'dapat dicatat: {error}',
                                    'warning'
                                )
                            else:
                                if notification_status == 'failed':
                                    flash(
                                        'Data langganan tersimpan, tetapi email notifikasi gagal '
                                        'dikirim. Anda dapat mencoba ulang dari riwayat email.',
                                        'warning'
                                    )
                                elif notification_status == 'skipped':
                                    flash(
                                        'Data langganan tersimpan. Notifikasi untuk pengiriman '
                                        'ini sudah pernah diproses.',
                                        'success'
                                    )
                                else:
                                    flash(
                                        'Data langganan tersimpan dan notifikasi email terkirim.',
                                        'success'
                                    )
                elif action == 'subscription_email_retry':
                    account_id = int(request.form.get('user_id', '0'))
                    notification_log_id = int(request.form.get('notification_log_id', '0'))
                    try:
                        sent = retry_subscription_notification(
                            account_id, notification_log_id
                        )
                    except ValueError as error:
                        flash(str(error), 'warning')
                    except RuntimeError as error:
                        current_app.logger.exception(
                            'Notifikasi langganan tidak dapat dicoba ulang.'
                        )
                        flash(f'Percobaan ulang gagal: {error}', 'danger')
                    else:
                        flash(
                            'Notifikasi email berhasil dikirim ulang.'
                            if sent else 'Notifikasi email gagal dikirim ulang.',
                            'success' if sent else 'danger'
                        )
                elif action == 'subscription_reminder_retry':
                    account_id = int(request.form.get('user_id', '0'))
                    reminder_log_id = int(request.form.get('reminder_log_id', '0'))
                    try:
                        sent = retry_subscription_payment_reminder(
                            account_id, reminder_log_id
                        )
                    except ValueError as error:
                        flash(str(error), 'warning')
                    except RuntimeError as error:
                        current_app.logger.exception(
                            'Pengingat pembayaran tidak dapat dicoba ulang.'
                        )
                        flash(f'Percobaan ulang gagal: {error}', 'danger')
                    else:
                        flash(
                            'Pengingat pembayaran berhasil dikirim ulang.'
                            if sent else 'Pengingat pembayaran gagal dikirim ulang.',
                            'success' if sent else 'danger'
                        )
                elif action == 'subscription_confirm':
                    account_id = int(request.form.get('user_id', '0'))
                    reference = request.form.get('payment_reference', '').strip()
                    duration_value = (
                        request.form.get('custom_period_days', '').strip()
                        or request.form.get('period_days', '').strip()
                    )
                    try:
                        duration_days = int(duration_value)
                        if not 1 <= duration_days <= 36500:
                            raise ValueError
                    except ValueError:
                        duration_days = 0
                        flash('Durasi perpanjangan harus antara 1 sampai 36.500 hari.', 'danger')
                    if duration_days:
                        if not reference or len(reference) > 100:
                            flash('Masukkan nomor bukti atau referensi pembayaran (maksimal 100 karakter).', 'danger')
                        else:
                            connection.commit()
                            connection.start_transaction()
                            cursor.execute(
                                """SELECT s.due_on,s.amount,s.reminder_email,
                                          u.nama_lengkap,
                                          COALESCE(NULLIF(st.nama_toko,''),u.nama_lengkap)
                                              AS store_name
                                   FROM subscriptions s
                                   JOIN users u ON u.id=s.owner_id AND u.role='admin'
                                   LEFT JOIN settings st ON st.owner_id=s.owner_id
                                   WHERE s.owner_id=%s AND u.deleted_at IS NULL
                                   FOR UPDATE""",
                                (account_id,)
                            )
                            subscription = cursor.fetchone()
                            if not subscription:
                                connection.rollback()
                                flash('Atur data langganan pelanggan sebelum mengonfirmasi pembayaran.', 'warning')
                            else:
                                cursor.execute(
                                    "SELECT id FROM subscription_renewals WHERE payment_reference=%s",
                                    (reference,)
                                )
                                if cursor.fetchone():
                                    connection.rollback()
                                    flash('Referensi pembayaran ini sudah pernah dikonfirmasi.', 'warning')
                                else:
                                    confirmed_on = jakarta_today()
                                    old_due_on = parse_subscription_date(
                                        subscription['due_on'], 'Tanggal jatuh tempo'
                                    )
                                    new_due_on = renewed_due_date(
                                        old_due_on, duration_days, confirmed_on
                                    )
                                    try:
                                        cursor.execute(
                                            """INSERT INTO subscription_renewals
                                                   (owner_id, payment_reference, confirmed_on,
                                                    period_days, amount, old_due_on, new_due_on,
                                                    confirmed_by)
                                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                                            (
                                                account_id, reference, confirmed_on,
                                                duration_days, subscription['amount'],
                                                old_due_on, new_due_on,
                                                session.get('user_id'),
                                            )
                                        )
                                    except mysql.connector.IntegrityError as error:
                                        connection.rollback()
                                        if error.errno == 1062:
                                            flash('Referensi pembayaran ini sudah pernah dikonfirmasi.', 'warning')
                                        else:
                                            raise
                                    else:
                                        cursor.execute(
                                            """UPDATE subscriptions
                                               SET due_on=%s, payment_status='paid',
                                                   period_days=%s
                                               WHERE owner_id=%s""",
                                            (new_due_on, duration_days, account_id)
                                        )
                                        cursor.execute(
                                            """UPDATE users
                                               SET active_from=IF(active_from IS NULL,NOW(),active_from),
                                                   active_until=%s
                                               WHERE id=%s AND role='admin' AND is_active=1""",
                                            (
                                                datetime.combine(new_due_on, datetime.max.time()),
                                                account_id,
                                            )
                                        )
                                        connection.commit()
                                        if subscription.get('reminder_email'):
                                            new_started_on = (
                                                old_due_on
                                                if old_due_on >= confirmed_on
                                                else confirmed_on
                                            )
                                            notification = {
                                                **subscription,
                                                'confirmed_on': confirmed_on,
                                                'period_days': duration_days,
                                                'new_started_on': new_started_on,
                                                'new_due_on': new_due_on,
                                                'payment_reference': reference,
                                            }
                                            event_digest = hashlib.sha256(
                                                reference.encode('utf-8')
                                            ).hexdigest()
                                            try:
                                                notification_status = (
                                                    queue_subscription_notification(
                                                        account_id,
                                                        new_due_on,
                                                        'payment_confirmed',
                                                        f'payment_confirmed:{account_id}:{event_digest}',
                                                        build_payment_confirmation_email(
                                                            notification
                                                        ),
                                                    )
                                                )
                                            except (
                                                RuntimeError, ValueError, TypeError,
                                                ArithmeticError, KeyError,
                                            ) as error:
                                                current_app.logger.exception(
                                                    'Pembayaran tersimpan tetapi email konfirmasi '
                                                    'gagal dicatat.'
                                                )
                                                flash(
                                                    f'Pembayaran dikonfirmasi dan langganan '
                                                    f'diperpanjang sampai '
                                                    f'{format_indonesian_date(new_due_on)}, tetapi '
                                                    f'email konfirmasi tidak dapat dicatat: {error}',
                                                    'warning'
                                                )
                                            else:
                                                if notification_status == 'sent':
                                                    flash(
                                                        f'Pembayaran dikonfirmasi dan masa aktif '
                                                        f'diperpanjang sampai '
                                                        f'{format_indonesian_date(new_due_on)}. '
                                                        'Email konfirmasi terkirim.',
                                                        'success'
                                                    )
                                                elif notification_status == 'failed':
                                                    flash(
                                                        f'Pembayaran dikonfirmasi dan masa aktif '
                                                        f'diperpanjang sampai '
                                                        f'{format_indonesian_date(new_due_on)}, '
                                                        'tetapi email gagal dikirim. Coba ulang '
                                                        'dari riwayat notifikasi.',
                                                        'warning'
                                                    )
                                                else:
                                                    flash(
                                                        f'Pembayaran dikonfirmasi dan masa aktif '
                                                        f'diperpanjang sampai '
                                                        f'{format_indonesian_date(new_due_on)}. '
                                                        'Email konfirmasi sudah diproses.',
                                                        'success'
                                                    )
                                        else:
                                            flash(
                                                f'Pembayaran dikonfirmasi dan masa aktif '
                                                f'diperpanjang sampai '
                                                f'{format_indonesian_date(new_due_on)}, tetapi '
                                                'email penerima belum diatur pada data langganan.',
                                                'warning'
                                            )
                elif action == 'status':
                    account_id = int(request.form.get('user_id', '0'))
                    # Form values are strings: the string "0" is truthy in
                    # Python, so use an explicit comparison to allow disabling.
                    activate = 1 if request.form.get('is_active') == '1' else 0
                    cursor.execute(
                        "SELECT role FROM users WHERE id=%s AND role IN ('admin','kasir','umkm')",
                        (account_id,)
                    )
                    target = cursor.fetchone()
                    if not target:
                        flash('Akun tidak ditemukan atau statusnya tidak dapat diubah.', 'warning')
                    elif target['role'] == 'kasir':
                        # Cashier access is controlled only by is_active; the
                        # admin/UMKM access dates do not apply to cashier accounts.
                        cursor.execute(
                            "UPDATE users SET is_active=%s WHERE id=%s AND role='kasir'",
                            (activate, account_id)
                        )
                        pass
                        connection.commit()
                        flash('Status akun kasir diperbarui.', 'success')
                    elif target['role'] == 'admin':
                        cursor.execute(
                            "SELECT started_on,due_on FROM subscriptions WHERE owner_id=%s",
                            (account_id,)
                        )
                        subscription = cursor.fetchone()
                        if subscription:
                            if activate:
                                started_on = parse_subscription_date(
                                    subscription['started_on'], 'Tanggal mulai'
                                )
                                due_on = parse_subscription_date(
                                    subscription['due_on'], 'Tanggal jatuh tempo'
                                )
                                cursor.execute(
                                    """UPDATE users
                                       SET is_active=1,active_from=%s,active_until=%s,
                                           duration_days=NULL
                                       WHERE id=%s AND role='admin'""",
                                    (
                                        datetime.combine(started_on, datetime.min.time()),
                                        datetime.combine(due_on, datetime.max.time()),
                                        account_id,
                                    )
                                )
                            else:
                                cursor.execute(
                                    "UPDATE users SET is_active=0 WHERE id=%s AND role='admin'",
                                    (account_id,)
                                )
                            connection.commit()
                            flash('Status akun diperbarui tanpa mengubah masa langganan.', 'success')
                        else:
                            cursor.execute(
                                """UPDATE users
                                   SET is_active=%s,
                                       active_from=IF(%s=1,NOW(),active_from),
                                       active_until=IF(%s=1 AND active_until<NOW(),NULL,active_until),
                                       duration_days=IF(%s=1 AND active_until<NOW(),NULL,duration_days)
                                   WHERE id=%s AND role='admin'""",
                                (activate, activate, activate, activate, account_id)
                            )
                            connection.commit()
                            flash('Status akun diperbarui.', 'success')
                    else:
                        cursor.execute(
                            """UPDATE users
                               SET is_active=%s,
                                   active_from=IF(%s=1,NOW(),active_from),
                                   active_until=IF(%s=1 AND active_until<NOW(),NULL,active_until),
                                   duration_days=IF(%s=1 AND active_until<NOW(),NULL,duration_days),
                                   umkm_access_managed=IF(role='umkm',1,umkm_access_managed)
                               WHERE id=%s AND role IN ('admin','umkm')""",
                            (activate, activate, activate, activate, account_id)
                        )
                        pass
                        connection.commit()
                        flash('Status akun diperbarui.', 'success')
                elif action == 'reset_password':
                    account_id = int(request.form.get('user_id', '0'))
                    password = request.form.get('password', '')
                    if len(password) < 10 or len(password) > 255:
                        flash('Password baru minimal 10 karakter.', 'danger')
                    else:
                        cursor.execute("UPDATE users SET password=%s WHERE id=%s AND role IN ('admin','kasir','umkm')", (hash_password(password), account_id))
                        if cursor.rowcount:
                            pass
                            connection.commit()
                            flash('Password akun berhasil direset.', 'success')
                        else:
                            flash('Akun tidak ditemukan.', 'warning')
                elif action == 'delete':
                    account_id = int(request.form.get('user_id', '0'))
                    cursor.execute(
                        "SELECT id,username,role,owner_id,nama_lengkap FROM users "
                        "WHERE id=%s AND role IN ('admin','kasir','umkm')",
                        (account_id,)
                    )
                    target = cursor.fetchone()
                    if not target:
                        flash('Akun tidak ditemukan atau tidak dapat dihapus.', 'warning')
                    else:
                        can_delete = True
                        if target['role'] == 'admin':
                            cursor.execute(
                                "SELECT COUNT(*) AS total FROM users "
                                "WHERE owner_id=%s AND role='kasir' AND deleted_at IS NULL",
                                (account_id,)
                            )
                            if cursor.fetchone()['total']:
                                can_delete = False
                                flash(
                                    'Hapus atau pindahkan akun kasir yang terhubung '
                                    'sebelum menghapus admin toko.',
                                    'warning'
                                )

                        if can_delete:
                            if target['role'] == 'admin':
                                cursor.execute(
                                    'DELETE FROM subscription_email_logs WHERE owner_id=%s',
                                    (account_id,)
                                )
                                cursor.execute(
                                    'DELETE FROM subscription_reminder_logs WHERE owner_id=%s',
                                    (account_id,)
                                )
                                cursor.execute(
                                    'DELETE FROM subscription_renewals WHERE owner_id=%s',
                                    (account_id,)
                                )
                                cursor.execute(
                                    'DELETE FROM subscriptions WHERE owner_id=%s',
                                    (account_id,)
                                )
                            transaction_owner_id = (
                                target['owner_id'] or account_id
                                if target['role'] in ('admin', 'umkm')
                                else None
                            )
                            if not delete_user_transaction_history(
                                cursor, account_id, transaction_owner_id
                            ):
                                connection.rollback()
                                flash(
                                    'Akun tidak dapat dihapus karena memiliki transaksi '
                                    'dengan retur penjualan yang harus dipertahankan.',
                                    'warning'
                                )
                            else:
                                cursor.execute(
                                    'UPDATE barcode_produk SET user_id = NULL WHERE user_id = %s',
                                    (account_id,)
                                )
                                cursor.execute(
                                    "DELETE FROM users WHERE id=%s AND role IN ('admin','kasir','umkm')",
                                    (account_id,)
                                )
                                if cursor.rowcount:
                                    connection.commit()
                                    flash(
                                        'Akun dan riwayat transaksinya dihapus permanen.',
                                        'success'
                                    )
                                else:
                                    connection.rollback()
                                    flash('Akun tidak ditemukan atau sudah dihapus.', 'warning')
            except mysql.connector.IntegrityError:
                connection.rollback()
                flash('Username sudah digunakan atau akun masih memiliki data terkait.', 'danger')
            except (TypeError, ValueError, OverflowError) as error:
                connection.rollback()
                flash(
                    str(error) if action == 'create_customer'
                    else 'Permintaan akun tidak valid.',
                    'danger'
                )
            except Error:
                connection.rollback()
                flash('Perubahan akun gagal disimpan.', 'danger')
            except Exception:
                connection.rollback()
                current_app.logger.exception('Unexpected error while managing a system user')
                flash('Terjadi kesalahan saat menyimpan akun. Periksa log server.', 'danger')
            if action in {'create', 'create_customer'} and request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                if created_account:
                    response = jsonify(success=True, account=created_account)
                    response.headers['Cache-Control'] = 'no-store, private'
                    return response
                messages = get_flashed_messages(with_categories=True)
                response = jsonify(success=False, message=messages[-1][1] if messages else 'Akun gagal dibuat.')
                response.status_code = 400
                response.headers['Cache-Control'] = 'no-store, private'
                return response
            if action != 'create' or not created_account:
                return redirect(url_for('main.system_users'))

        filters = {
            'search': request.args.get('search', '').strip(),
            'role': request.args.get('role', '').strip(),
            'status': request.args.get('status', '').strip(),
            'sort': request.args.get('sort', 'newest'),
        }
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        clauses = ["u.role IN ('admin','kasir','umkm')", 'u.deleted_at IS NULL']
        params = []
        if filters['search']:
            clauses.append(
                '(u.username LIKE %s OR u.nama_lengkap LIKE %s '
                'OR store_settings.nama_toko LIKE %s)'
            )
            params.extend([f"%{filters['search']}%"] * 3)
        if filters['role'] in {'admin', 'kasir', 'umkm'}:
            clauses.append('u.role=%s'); params.append(filters['role'])
        if filters['status'] == 'active':
            clauses.append("((u.role='kasir' AND u.is_active=1) OR (u.role IN ('admin','umkm') AND u.is_active=1 AND (u.active_from IS NULL OR u.active_from<=NOW()) AND (u.active_until IS NULL OR u.active_until>=NOW())))")
        elif filters['status'] == 'inactive':
            clauses.append("((u.role='kasir' AND u.is_active=0) OR (u.role IN ('admin','umkm') AND (u.is_active=0 OR (u.active_from IS NOT NULL AND u.active_from>NOW()) OR (u.active_until IS NOT NULL AND u.active_until<NOW()))))")
        where = ' WHERE ' + ' AND '.join(clauses)
        cursor.execute(
            'SELECT COUNT(*) total FROM users u '
            'LEFT JOIN settings store_settings ON store_settings.owner_id=u.id' + where,
            tuple(params)
        )
        total = cursor.fetchone()['total']
        page_size = 12
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        sort = 'u.username ASC' if filters['sort'] == 'username' else 'u.created_at DESC, u.id DESC'
        cursor.execute('''SELECT u.id,u.username,u.nama_lengkap,u.role,u.owner_id,u.is_active,u.active_from,u.active_until,u.duration_days,u.created_at,
                                 CASE WHEN u.role='kasir' AND u.is_active=1 THEN 1 WHEN u.role IN ('admin','umkm') AND u.is_active=1 AND (u.active_from IS NULL OR u.active_from<=NOW()) AND (u.active_until IS NULL OR u.active_until>=NOW()) THEN 1 ELSE 0 END access_active,
                                 parent.nama_lengkap owner_name,
                                 COALESCE(NULLIF(store_settings.nama_toko,''),u.nama_lengkap) store_name,
                                 sub.whatsapp_phone,sub.started_on,sub.due_on,sub.amount,
                                 sub.payment_status,sub.period_days,sub.reminder_email
                          FROM users u
                          LEFT JOIN users parent ON parent.id=u.owner_id
                          LEFT JOIN settings store_settings ON store_settings.owner_id=u.id
                          LEFT JOIN subscriptions sub ON sub.owner_id=u.id''' + where +
                       f' ORDER BY {sort} LIMIT %s OFFSET %s', tuple(params + [page_size, (page - 1) * page_size]))
        users = cursor.fetchall()
        admin_ids = [user['id'] for user in users if user['role'] == 'admin']
        renewal_history = {}
        reminder_history = {}
        if admin_ids:
            placeholders = ','.join(['%s'] * len(admin_ids))
            cursor.execute(
                f"""SELECT r.owner_id,r.payment_reference,r.confirmed_on,r.period_days,
                           r.amount,r.old_due_on,r.new_due_on,r.created_at,
                           confirmer.nama_lengkap AS confirmed_by_name
                    FROM subscription_renewals r
                    LEFT JOIN users confirmer ON confirmer.id=r.confirmed_by
                    WHERE r.owner_id IN ({placeholders})
                    ORDER BY r.confirmed_on DESC,r.id DESC""",
                tuple(admin_ids)
            )
            for renewal in cursor.fetchall():
                renewal['amount_display'] = format_subscription_amount(renewal['amount'])
                renewal_history.setdefault(renewal['owner_id'], []).append(renewal)
            cursor.execute(
                f"""SELECT id,owner_id,due_on,recipient_email,reminder_type,status,
                           attempt_count,last_error,sent_at,created_at,updated_at
                    FROM subscription_reminder_logs
                    WHERE owner_id IN ({placeholders})
                    ORDER BY created_at DESC,id DESC""",
                tuple(admin_ids)
            )
            for reminder in cursor.fetchall():
                reminder['log_source'] = 'reminder'
                if reminder['status'] != 'sent':
                    reminder['sent_at'] = (
                        reminder.get('updated_at') or reminder.get('created_at')
                    )
                reminder_history.setdefault(reminder['owner_id'], []).append(reminder)
            cursor.execute(
                f"""SELECT id,owner_id,due_on,recipient_email,
                           notification_type AS reminder_type,status,attempt_count,
                           last_error,sent_at,created_at,updated_at,
                           'notification' AS log_source
                    FROM subscription_email_logs
                    WHERE owner_id IN ({placeholders})
                    ORDER BY created_at DESC,id DESC""",
                tuple(admin_ids)
            )
            for notification in cursor.fetchall():
                if notification['status'] != 'sent':
                    notification['sent_at'] = (
                        notification.get('updated_at')
                        or notification.get('created_at')
                    )
                reminder_history.setdefault(
                    notification['owner_id'], []
                ).append(notification)
        today = jakarta_today()
        for user in users:
            state = subscription_state(user, today)
            user.update(state)
            if user['role'] == 'admin' and user.get('due_on') and not user['access_active']:
                user['service_status_label'] = 'Terkunci'
            user['renewals'] = renewal_history.get(user['id'], [])
            user['reminder_history'] = reminder_history.get(user['id'], [])
            if user['role'] == 'admin':
                user['subscription_event_key'] = uuid.uuid4().hex
                for notification in user['reminder_history']:
                    notification['retry_allowed'] = (
                        notification['status'] == 'failed'
                        and (
                            notification['log_source'] == 'notification'
                            or notification['due_on'] == user.get('due_on')
                        )
                    )
                user['reminder_history'].sort(
                    key=lambda entry: entry.get('created_at') or datetime.min,
                    reverse=True,
                )
            user['amount_display'] = format_subscription_amount(user.get('amount'))
            user['whatsapp_link'] = build_subscription_whatsapp_link(
                user.get('whatsapp_phone'), user.get('store_name'),
                user.get('due_on'), user.get('amount'), today
            )
        cursor.execute("SELECT id,nama_lengkap FROM users WHERE role='admin' AND deleted_at IS NULL ORDER BY nama_lengkap")
        admins = cursor.fetchall()
        page_html = render_template(
            'system_users.html', users=users, admins=admins, filters=filters,
            page=page, pages=pages, total=total,
            one_time_credentials=created_account if request.method == 'POST' else None
        )
        if request.method == 'POST' and created_account:
            response = make_response(page_html)
            response.headers['Cache-Control'] = 'no-store, private'
            return response
        return page_html
    finally:
        cursor.close()
        connection.close()


@main_bp.route('/role-permissions', methods=['GET', 'POST'])
@login_required
@web_admin_required
def system_roles():
    connection = get_db_connection()
    if not connection:
        return render_template(
            'system_roles.html', admins=[], permissions=ROUTE_PERMISSIONS,
            permission_labels=PERMISSION_LABELS, selected_admin=None, values={}
        )
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT id,username,nama_lengkap FROM users
               WHERE role='admin' ORDER BY nama_lengkap,username"""
        )
        admins = cursor.fetchall()
        requested_admin_id = request.values.get('admin_id', '')
        try:
            selected_admin_id = int(requested_admin_id) if requested_admin_id else None
        except ValueError:
            selected_admin_id = None

        if request.method == 'POST':
            selected_admin = next(
                (admin for admin in admins if admin['id'] == selected_admin_id),
                None
            )
            if not selected_admin:
                flash('Pilih akun admin yang valid untuk mengatur hak akses.', 'danger')
                return redirect(url_for('main.system_roles'))
            cursor.execute(
                'DELETE FROM user_permissions WHERE user_id=%s',
                (selected_admin_id,)
            )
            for permission in ROUTE_PERMISSIONS:
                allowed = int(request.form.get(f'permission:{permission}') == '1')
                cursor.execute(
                    """INSERT INTO user_permissions
                       (user_id,permission_key,is_allowed,updated_by)
                       VALUES (%s,%s,%s,%s)""",
                    (selected_admin_id, permission, allowed, session['user_id'])
                )
            connection.commit()
            flash('Hak akses akun admin berhasil diperbarui.', 'success')
            return redirect(url_for('main.system_roles', admin_id=selected_admin_id))

        selected_admin = next(
            (admin for admin in admins if admin['id'] == selected_admin_id),
            admins[0] if admins else None
        )
        values = {}
        if selected_admin:
            cursor.execute(
                'SELECT permission_key,is_allowed FROM role_permissions WHERE role=%s',
                ('admin',)
            )
            inherited_permissions = {
                row['permission_key']: bool(row['is_allowed'])
                for row in cursor.fetchall()
            }
            cursor.execute(
                'SELECT permission_key,is_allowed FROM user_permissions WHERE user_id=%s',
                (selected_admin['id'],)
            )
            custom_permissions = {
                row['permission_key']: bool(row['is_allowed'])
                for row in cursor.fetchall()
            }
            for permission in ROUTE_PERMISSIONS:
                legacy_key = LEGACY_PERMISSION_KEYS[permission]
                values[permission] = custom_permissions.get(
                    permission,
                    inherited_permissions.get(legacy_key, True)
                )
        return render_template(
            'system_roles.html', admins=admins, permissions=ROUTE_PERMISSIONS,
            permission_labels=PERMISSION_LABELS, selected_admin=selected_admin,
            values=values
        )
    except Error:
        current_app.logger.exception('Halaman pengaturan hak akses gagal dimuat.')
        connection.rollback()
        flash('Hak akses belum dapat dimuat.', 'danger')
        return render_template(
            'system_roles.html', admins=[], permissions=ROUTE_PERMISSIONS,
            permission_labels=PERMISSION_LABELS, selected_admin=None, values={}
        )
    finally:
        cursor.close()
        connection.close()


@main_bp.route('/kasir-permissions', methods=['GET', 'POST'])
@login_required
@admin_required
def kasir_permissions():
    owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return render_template(
            'kasir_permissions.html', kasirs=[], permissions=KASIR_PERMISSION_ORDER,
            permission_labels=PERMISSION_LABELS, selected_kasir=None, values={}
        )

    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """SELECT id, username, nama_lengkap FROM users
               WHERE owner_id=%s AND role='kasir' AND deleted_at IS NULL
               ORDER BY nama_lengkap, username""",
            (owner_id,)
        )
        kasirs = cursor.fetchall()
        requested_kasir_id = request.values.get('kasir_id', '')
        try:
            selected_kasir_id = int(requested_kasir_id) if requested_kasir_id else None
        except ValueError:
            selected_kasir_id = None

        if request.method == 'POST':
            selected_kasir = next(
                (kasir for kasir in kasirs if kasir['id'] == selected_kasir_id),
                None
            )
            if not selected_kasir:
                flash('Pilih akun kasir milik toko Anda.', 'danger')
                return redirect(url_for('main.kasir_permissions'))
            if (
                request.form.get('permission:menu.kas_shift') != '1'
                and any(
                    request.form.get(f'permission:{permission}') == '1'
                    for permission in ('menu.transaksi', 'menu.scanner')
                )
            ):
                flash(
                    'Akses Kas / Shift harus diaktifkan jika Transaksi atau Scanner diizinkan.',
                    'danger'
                )
                return redirect(url_for(
                    'main.kasir_permissions', kasir_id=selected_kasir_id
                ))
            cursor.execute(
                'DELETE FROM user_permissions WHERE user_id=%s',
                (selected_kasir_id,)
            )
            for permission in KASIR_PERMISSION_ORDER:
                allowed = int(request.form.get(f'permission:{permission}') == '1')
                cursor.execute(
                    """INSERT INTO user_permissions
                       (user_id,permission_key,is_allowed,updated_by)
                       VALUES (%s,%s,%s,%s)""",
                    (selected_kasir_id, permission, allowed, session['user_id'])
                )
            connection.commit()
            flash('Hak akses kasir berhasil diperbarui.', 'success')
            return redirect(url_for('main.kasir_permissions', kasir_id=selected_kasir_id))

        selected_kasir = next(
            (kasir for kasir in kasirs if kasir['id'] == selected_kasir_id),
            kasirs[0] if kasirs else None
        )
        values = {}
        if selected_kasir:
            cursor.execute(
                'SELECT permission_key,is_allowed FROM role_permissions WHERE role=%s',
                ('kasir',)
            )
            inherited_permissions = {
                row['permission_key']: bool(row['is_allowed'])
                for row in cursor.fetchall()
            }
            cursor.execute(
                'SELECT permission_key,is_allowed FROM user_permissions WHERE user_id=%s',
                (selected_kasir['id'],)
            )
            custom_permissions = {
                row['permission_key']: bool(row['is_allowed'])
                for row in cursor.fetchall()
            }
            for permission in KASIR_PERMISSION_ORDER:
                values[permission] = custom_permissions.get(
                    permission,
                    _default_permission('kasir', permission, inherited_permissions)
                )
        return render_template(
            'kasir_permissions.html', kasirs=kasirs,
            permissions=KASIR_PERMISSION_ORDER,
            permission_labels=PERMISSION_LABELS,
            selected_kasir=selected_kasir, values=values
        )
    except Error:
        current_app.logger.exception('Hak akses kasir gagal dimuat atau disimpan.')
        connection.rollback()
        flash('Hak akses kasir belum dapat diproses.', 'danger')
        return render_template(
            'kasir_permissions.html', kasirs=[], permissions=KASIR_PERMISSION_ORDER,
            permission_labels=PERMISSION_LABELS, selected_kasir=None, values={}
        )
    finally:
        if cursor:
            cursor.close()
        connection.close()


@main_bp.route('/api/admin/toggle-user', methods=['POST'])
@web_admin_required
def api_toggle_user():
    """Toggle user active status via AJAX"""
    try:
        user_id = request.json.get('user_id')
        is_active = request.json.get('is_active', 0)
        
        connection = get_db_connection()
        if connection:
            cursor = connection.cursor(dictionary=True)
            
            # If activating, set active_from to now if not set
            if is_active == 1:
                cursor.execute("SELECT active_from FROM users WHERE id=%s", (user_id,))
                user = cursor.fetchone()
                if not user or not user.get('active_from'):
                    active_from = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    cursor.execute("UPDATE users SET is_active=1, active_from=%s WHERE id=%s AND role IN ('admin','umkm')", 
                                 (active_from, user_id))
                else:
                    cursor.execute("UPDATE users SET is_active=1 WHERE id=%s AND role IN ('admin','umkm')", (user_id,))
            else:
                cursor.execute("UPDATE users SET is_active=0 WHERE id=%s AND role IN ('admin','umkm')", (user_id,))
            
            pass
            
            connection.commit()
            
            # Return updated user data
            cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE id=%s", (user_id,))
            user = cursor.fetchone()
            cursor.close()
            connection.close()
            
            if user:
                return jsonify({
                    'success': True,
                    'user': {
                        'id': user['id'],
                        'username': user['username'],
                        'nama_lengkap': user['nama_lengkap'],
                        'active_from': user['active_from'],
                        'active_until': user['active_until'],
                        'duration_days': user['duration_days'],
                        'is_active': user['is_active']
                    }
                })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
    return jsonify({'success': False, 'error': 'Gagal update'}), 400


@main_bp.route('/api/admin/bulk-action', methods=['POST'])
@web_admin_required
def api_bulk_action():
    """Handle bulk actions via AJAX"""
    try:
        data = request.json
        action = data.get('action')
        selected_users = data.get('selected_users', [])
        extend_days = int(data.get('extend_days', 0))
        
        if not selected_users:
            return jsonify({'success': False, 'error': 'Tidak ada pengguna yang dipilih'}), 400
        
        connection = get_db_connection()
        if connection:
            cursor = connection.cursor(dictionary=True)
            
            for uid in selected_users:
                try:
                    if action == 'deactivate':
                        cursor.execute("UPDATE users SET is_active=0 WHERE id=%s AND role IN ('admin','umkm')", (uid,))
                        pass
                    elif action == 'activate':
                        active_from = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                        if extend_days > 0:
                            active_until = (datetime.now() + timedelta(days=extend_days)).strftime('%Y-%m-%d %H:%M:%S')
                            cursor.execute("UPDATE users SET is_active=1, active_from=%s, active_until=%s, duration_days=%s WHERE id=%s AND role IN ('admin','umkm')",
                                         (active_from, active_until, extend_days, uid))
                        else:
                            cursor.execute("UPDATE users SET is_active=1, active_from=%s WHERE id=%s AND role IN ('admin','umkm')",
                                         (active_from, uid))
                        pass
                    elif action == 'extend' and extend_days > 0:
                        cursor.execute("SELECT active_until FROM users WHERE id=%s", (uid,))
                        row = cursor.fetchone()
                        cur_until = row.get('active_until') if row else None
                        base = datetime.now() if not cur_until else cur_until
                        new_until = (base + timedelta(days=extend_days)).strftime('%Y-%m-%d %H:%M:%S')
                        cursor.execute("UPDATE users SET active_until=%s, is_active=1 WHERE id=%s AND role IN ('admin','umkm')",
                                     (new_until, uid))
                        pass
                except Exception:
                    continue
            
            connection.commit()
            
            # Return updated users list
            cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE role='admin' ORDER BY id DESC")
            users = cursor.fetchall()
            cursor.close()
            connection.close()
            
            return jsonify({
                'success': True,
                'message': 'Aksi massal berhasil dijalankan',
                'users': [
                    {
                        'id': u['id'],
                        'username': u['username'],
                        'nama_lengkap': u['nama_lengkap'],
                        'active_from': u['active_from'],
                        'active_until': u['active_until'],
                        'duration_days': u['duration_days'],
                        'is_active': u['is_active']
                    } for u in users
                ]
            })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
    return jsonify({'success': False, 'error': 'Gagal'}), 400


@main_bp.route('/api/admin/update-dates', methods=['POST'])
@web_admin_required
def api_update_dates():
    """Update user dates via AJAX"""
    try:
        data = request.json
        user_id = data.get('user_id')
        active_from = data.get('active_from')
        duration_days = data.get('duration_days')
        
        connection = get_db_connection()
        if connection:
            cursor = connection.cursor(dictionary=True)
            
            # Auto-compute active_until if duration provided
            active_until = None
            if active_from and duration_days:
                try:
                    af_dt = datetime.fromisoformat(active_from.replace('T', ' '))
                    au_dt = af_dt + timedelta(days=int(duration_days))
                    active_until = au_dt.strftime('%Y-%m-%d %H:%M:%S')
                except Exception:
                    pass
            
            cursor.execute("UPDATE users SET active_from=%s, active_until=%s, duration_days=%s WHERE id=%s",
                         (active_from, active_until, duration_days, user_id))
            pass
            
            connection.commit()
            
            # Return updated user
            cursor.execute("SELECT id, username, nama_lengkap, role, active_from, active_until, duration_days, is_active FROM users WHERE id=%s", (user_id,))
            user = cursor.fetchone()
            cursor.close()
            connection.close()
            
            if user:
                return jsonify({
                    'success': True,
                    'user': {
                        'id': user['id'],
                        'active_from': user['active_from'],
                        'active_until': user['active_until'],
                        'duration_days': user['duration_days']
                    }
                })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
    return jsonify({'success': False, 'error': 'Gagal update'}), 400

@main_bp.route('/barang', methods=['GET', 'POST'])
@login_required
def barang():
    current_user_id = session.get('user_id')
    owner_id = get_account_owner_id(current_user_id)
    is_admin = session.get('role') == 'admin'
    if not is_admin and session.get('role') != 'kasir':
        abort(403)
    if request.method == 'POST':
        action = request.form.get('action')
        if not is_admin and action != 'add':
            abort(403)
        
        if action == 'add':
            kode_barang = request.form.get('kode_barang')
            nama_barang = request.form.get('nama_barang', '').strip().upper()
            kategori_id = request.form.get('kategori_id')
            try:
                harga_beli = parse_indonesian_number(request.form.get('harga_beli'))
                harga_jual = parse_indonesian_number(request.form.get('harga_jual'))
            except (TypeError, ValueError):
                flash('Harga beli dan harga jual harus berupa angka yang valid.', 'danger')
                return redirect(url_for('main.barang'))
            try:
                stok = int(request.form.get('stok', '0'))
            except (TypeError, ValueError):
                flash('Stok awal harus berupa bilangan bulat yang valid.', 'danger')
                return redirect(url_for('main.barang'))
            stock_reason = request.form.get('alasan_stok', '').strip()
            if stok < 0 or (stok > 0 and not stock_reason):
                flash('Stok awal tidak boleh negatif dan wajib disertai alasan.', 'danger')
                return redirect(url_for('main.barang'))
            if len(stock_reason) > 255:
                flash('Alasan stok awal maksimal 255 karakter.', 'danger')
                return redirect(url_for('main.barang'))
            barcode = request.form.get('barcode')
            deskripsi = request.form.get('deskripsi')

            allowed_categories = {str(category['id']) for category in get_all_kategori(owner_id)}
            if str(kategori_id) not in allowed_categories:
                flash('Kategori tidak valid untuk akun Anda.', 'danger')
                return redirect(url_for('main.barang'))

            existing_connection = get_db_connection()
            duplicate_code = False
            if existing_connection:
                existing_cursor = existing_connection.cursor()
                existing_cursor.execute(
                    "SELECT id FROM barang WHERE kode_barang = %s AND user_id = %s LIMIT 1",
                    (kode_barang, owner_id)
                )
                duplicate_code = existing_cursor.fetchone() is not None
                existing_cursor.close()
                existing_connection.close()

            if duplicate_code:
                flash('Kode produk tersebut sudah digunakan di katalog Anda.', 'danger')
                return redirect(url_for('main.barang'))
            
            result = add_barang(
                kode_barang, nama_barang, kategori_id, harga_beli, harga_jual,
                stok, barcode, deskripsi, user_id=owner_id,
                stock_reason=stock_reason, actor_id=current_user_id,
                actor_name=session.get('nama_lengkap'),
                actor_role=session.get('role')
            )
            if result:
                flash('Barang berhasil ditambahkan!', 'success')
            else:
                flash('Gagal menambahkan barang!', 'danger')
        
        elif action == 'edit':
            barang_id = request.form.get('barang_id')
            kode_barang = request.form.get('kode_barang')
            nama_barang = request.form.get('nama_barang', '').strip().upper()
            kategori_id = request.form.get('kategori_id')
            try:
                harga_beli = parse_indonesian_number(request.form.get('harga_beli'))
                harga_jual = parse_indonesian_number(request.form.get('harga_jual'))
            except (TypeError, ValueError):
                flash('Harga beli dan harga jual harus berupa angka yang valid.', 'danger')
                return redirect(url_for('main.barang'))
            barcode = request.form.get('barcode')
            deskripsi = request.form.get('deskripsi')

            result = update_barang(
                barang_id, kode_barang, nama_barang, kategori_id, harga_beli,
                harga_jual, barcode, deskripsi, user_id=owner_id
            )
            if result:
                flash('Barang berhasil diperbarui!', 'success')
            else:
                flash('Gagal memperbarui barang!', 'danger')
        
        elif action == 'delete':
            barang_id = request.form.get('barang_id')
            # Verify item exists and belongs to current user before deletion
            barang_row = get_barang_by_id(barang_id, user_id=owner_id)
            if not barang_row:
                flash('Barang tidak ditemukan atau bukan milik Anda.', 'danger')
            else:
                result = delete_barang(barang_id, user_id=owner_id)
                if result:
                    flash('Barang berhasil dihapus dari katalog.', 'success')
                else:
                    flash('Barang gagal dihapus dari katalog.', 'danger')
        
        return redirect(url_for('main.barang'))
    
    barang_list = get_all_barang(user_id=owner_id)
    kategori_list = get_all_kategori(user_id=owner_id)
    return render_template('barang.html', barang_list=barang_list, kategori_list=kategori_list, is_admin=is_admin)

@main_bp.route('/barcode-produk', methods=['GET', 'POST'])
@login_required
@admin_required
def barcode_produk():
    current_user_id = session.get('user_id')
    search_query = request.args.get('search', '').strip()

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            nama_barang = request.form.get('nama_barang', '').strip().upper()
            kategori_id = request.form.get('kategori_id', type=int)
            deskripsi = request.form.get('deskripsi', '').strip() or None
            try:
                harga_beli = parse_indonesian_number(request.form.get('harga_beli', ''))
                harga_jual = parse_indonesian_number(request.form.get('harga_jual', ''))
                stok = int(request.form.get('stok', ''))
                jumlah_label = int(request.form.get('jumlah_label', 1))
            except (TypeError, ValueError):
                harga_beli = harga_jual = -1
                stok = -1
                jumlah_label = 0

            if (not nama_barang or len(nama_barang) > 200 or kategori_id is None
                    or harga_beli < 0 or harga_jual < 0 or stok < 0
                    or jumlah_label < 1 or jumlah_label > 1000):
                flash('Lengkapi data produk dengan benar. Stok tidak boleh negatif dan jumlah label harus 1 sampai 1000.', 'danger')
                return redirect(url_for('main.barcode_produk', search=search_query))
            stock_reason = request.form.get('alasan_stok', '').strip()
            if (stok > 0 and not stock_reason) or len(stock_reason) > 255:
                flash('Alasan stok awal wajib diisi maksimal 255 karakter.', 'danger')
                return redirect(url_for('main.barcode_produk', search=search_query))

            result = add_barcode_produk(
                nama_barang, kategori_id, harga_beli, harga_jual, stok,
                jumlah_label, deskripsi, user_id=current_user_id,
                stock_reason=stock_reason, actor_id=current_user_id,
                actor_name=session.get('nama_lengkap'),
                actor_role=session.get('role')
            )
            if result:
                flash(f'Produk berhasil dibuat dengan ID barcode {result}.', 'success')
            else:
                flash('Produk dan barcode gagal disimpan. Periksa kategori dan kode yang digunakan.', 'danger')

        elif action == 'edit':
            barcode_id = request.form.get('barcode_id')
            nama_barang = request.form.get('nama_barang', '').strip().upper()
            kategori_id = request.form.get('kategori_id')
            try:
                harga_beli = parse_indonesian_number(request.form.get('harga_beli'))
                harga_jual = parse_indonesian_number(request.form.get('harga_jual'))
            except (TypeError, ValueError):
                flash('Harga beli dan harga jual harus berupa angka yang valid.', 'danger')
                return redirect(url_for('main.barcode_produk', search=search_query))
            jumlah_label = request.form.get('jumlah_label', 1)
            deskripsi = request.form.get('deskripsi')

            result = update_barcode_produk(
                barcode_id, nama_barang, kategori_id, harga_beli, harga_jual,
                jumlah_label, deskripsi, user_id=current_user_id
            )
            if result:
                flash('Barcode produk berhasil diperbarui!', 'success')
            else:
                flash('Gagal memperbarui barcode produk!', 'danger')

        elif action == 'delete':
            barcode_id = request.form.get('barcode_id')
            result = delete_barcode_produk(barcode_id, user_id=current_user_id)
            if result:
                flash('Barcode produk berhasil dihapus!', 'success')
            else:
                flash('Gagal menghapus barcode produk!', 'danger')

        return redirect(url_for('main.barcode_produk', search=search_query))

    barcode_list = get_all_barcode_produk(user_id=current_user_id, search_query=search_query)
    kategori_list = get_all_kategori(user_id=current_user_id)
    return render_template(
        'barcode_produk.html', barcode_list=barcode_list, kategori_list=kategori_list,
        search_query=search_query
    )


@main_bp.route('/barcode-produk/<int:barcode_id>/pdf')
@login_required
@admin_required
def download_barcode_produk_pdf(barcode_id):
    current_user_id = session.get('user_id')
    barcode_product = get_barcode_produk_by_id(barcode_id, user_id=current_user_id)
    if not barcode_product:
        abort(404)
    return export_barcode_produk_to_pdf(barcode_product)

@main_bp.route('/kategori', methods=['GET', 'POST'])
@login_required
@admin_required
def kategori():
    current_user_id = session.get('user_id')
    if request.method == 'POST':
        action = request.form.get('action')
        
        if action == 'add':
            nama_kategori = request.form.get('nama_kategori', '').strip().upper()
            deskripsi = request.form.get('deskripsi')
            
            result = add_kategori(nama_kategori, deskripsi, user_id=current_user_id)
            if result:
                flash('Kategori berhasil ditambahkan!', 'success')
            else:
                flash('Gagal menambahkan kategori!', 'danger')
        
        elif action == 'edit':
            kategori_id = request.form.get('kategori_id')
            nama_kategori = request.form.get('nama_kategori', '').strip().upper()
            deskripsi = request.form.get('deskripsi')
            
            result = update_kategori(kategori_id, nama_kategori, deskripsi, user_id=current_user_id)
            if result:
                flash('Kategori berhasil diperbarui!', 'success')
            else:
                flash('Gagal memperbarui kategori!', 'danger')
        
        elif action == 'delete':
            kategori_id = request.form.get('kategori_id')
            result = delete_kategori(kategori_id, user_id=current_user_id)
            if result:
                flash('Kategori berhasil dihapus!', 'success')
            else:
                flash('Gagal menghapus kategori!', 'danger')
        
        return redirect(url_for('main.kategori'))
    
    kategori_list = get_all_kategori(user_id=current_user_id)
    return render_template('kategori.html', kategori_list=kategori_list)


@main_bp.route('/member', methods=['GET', 'POST'])
@login_required
@admin_required
def member():
    owner_id = get_account_owner_id(session.get('user_id'))
    if request.method == 'POST':
        action = request.form.get('action')
        nama = request.form.get('nama', '').strip()
        telepon = request.form.get('telepon', '').strip()
        email = request.form.get('email', '').strip()
        alamat = request.form.get('alamat', '').strip()
        try:
            diskon_persen = float(request.form.get('diskon_persen', 0))
        except (TypeError, ValueError):
            diskon_persen = -1

        if action in ('add', 'edit') and (not nama or not telepon or not 0 <= diskon_persen <= 100):
            flash('Nama, nomor telepon, dan diskon 0 sampai 100% wajib diisi dengan benar.', 'danger')
            return redirect(url_for('main.member'))

        if action == 'add':
            result = add_member(owner_id, nama, telepon, email, alamat, diskon_persen)
            flash('Member berhasil ditambahkan!' if result else 'Gagal menambahkan member.', 'success' if result else 'danger')
        elif action == 'edit':
            try:
                member_id = int(request.form.get('member_id', ''))
            except ValueError:
                member_id = 0
            aktif = 1 if request.form.get('aktif') else 0
            result = update_member(member_id, owner_id, nama, telepon, email, alamat, diskon_persen, aktif)
            flash('Data member berhasil diperbarui!' if result else 'Gagal memperbarui member.', 'success' if result else 'danger')
        elif action == 'delete':
            try:
                member_id = int(request.form.get('member_id', ''))
            except ValueError:
                member_id = 0
            result = delete_member(member_id, owner_id)
            flash('Member berhasil dihapus!' if result else 'Gagal menghapus member.', 'success' if result else 'danger')
        return redirect(url_for('main.member'))

    return render_template('member.html', member_list=get_all_members(owner_id))


@main_bp.route('/api/member-lookup')
@login_required
def member_lookup():
    nama = request.args.get('nama', '').strip()
    if not nama:
        return jsonify({'success': False})
    found_member = get_member_by_name(nama, get_account_owner_id(session.get('user_id')))
    if not found_member:
        return jsonify({'success': False})
    return jsonify({
        'success': True,
        'member': {
            'id': found_member['id'],
            'nama': found_member['nama'],
            'diskon_persen': float(found_member['diskon_persen'])
        }
    })

@main_bp.route('/scanner')
@login_required
def scanner():
    cart = [
        calculate_cart_item_totals(item) for item in session.get('cart', [])
    ]
    session['cart'] = cart
    session.modified = True
    if session.get('role') == 'admin':
        scanner_permissions = _load_user_permissions(
            'admin', session.get('user_id')
        )
        camera_enabled = scanner_permissions.get('feature.scanner_camera', False)
        external_enabled = scanner_permissions.get('feature.scanner_external', False)
    else:
        camera_enabled = True
        external_enabled = True
    return render_template(
        'scanner.html', cart=cart,
        cart_member_id=session.get('cart_member_id'),
        cart_member_name=session.get('cart_member_name', ''),
        scanner_camera_enabled=camera_enabled,
        scanner_external_enabled=external_enabled
    )

@main_bp.route('/scan-barcode', methods=['POST'])
@login_required
def scan_barcode():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'message': 'Barcode tidak boleh kosong.'}), 400
    barcode = data.get('barcode')
    if not isinstance(barcode, str) or not barcode.strip():
        return jsonify({'success': False, 'message': 'Barcode tidak boleh kosong.'}), 400
    barcode = barcode.strip()
    scan_mode = data.get('mode', 'camera')
    mode_permissions = {
        'camera': 'feature.scanner_camera',
        'external': 'feature.scanner_external',
    }
    if not isinstance(scan_mode, str) or scan_mode not in mode_permissions:
        return jsonify({'success': False, 'message': 'Mode scanner tidak valid.'}), 400
    if (
        session.get('role') == 'admin'
        and not _role_has_permission(
            'admin', mode_permissions[scan_mode], session.get('user_id')
        )
    ):
        return jsonify({
            'success': False,
            'message': 'Mode scanner ini dinonaktifkan untuk akun Anda.',
        }), 403
    
    connection = get_db_connection()
    if connection:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT b.id, b.kode_barang, b.nama_barang, b.harga_jual, b.stok
            FROM barang b
            WHERE (b.barcode = %s OR b.kode_barang = %s)
              AND b.user_id = (
                  SELECT CASE
                      WHEN u.role = 'admin' THEN u.id
                      ELSE COALESCE(NULLIF(u.owner_id, 0), u.id)
                  END
                  FROM users u
                  WHERE u.id = %s
              )
            LIMIT 1
        """, (barcode, barcode, session.get('user_id')))
        barang = cursor.fetchone()
        cursor.close()
        connection.close()
        
        if barang:
            cart = session.get('cart', [])
            existing_item = next((item for item in cart if str(item['id']) == str(barang['id'])), None)
            stok = int(barang.get('stok') or 0)
            if stok <= 0:
                return jsonify({
                    'success': False,
                    'message': f"Stok {barang['nama_barang']} habis. Segera isi kembali sebelum menambahkan ke keranjang."
                }), 409
            requested_quantity = (int(existing_item['jumlah']) if existing_item else 0) + 1
            if requested_quantity > stok:
                return jsonify({
                    'success': False,
                    'message': f"Stok {barang['nama_barang']} tidak mencukupi. Stok tersedia: {stok}."
                }), 409
            if existing_item:
                existing_item['jumlah'] = requested_quantity
                existing_item['stok'] = stok
                existing_item.update(calculate_cart_item_totals(existing_item))
                existing_item.update(_apply_saved_member_discount(existing_item))
            else:
                new_item = {
                    'id': barang['id'],
                    'kode_barang': barang['kode_barang'],
                    'nama_barang': barang['nama_barang'],
                    'harga_jual': float(barang['harga_jual']),
                    'jumlah': 1,
                    'stok': stok,
                    'diskon_tipe': 'none',
                    'diskon_nilai': 0,
                    'diskon_sumber': 'none',
                }
                cart.append(_apply_saved_member_discount(new_item))
            session['cart'] = cart
            session.modified = True
            return jsonify({'success': True, 'barang': barang, 'cart': cart})
        else:
            return jsonify({'success': False, 'message': 'Barang tidak ditemukan!'})
    
    return jsonify({'success': False, 'message': 'Gagal terhubung ke database!'})

@main_bp.route('/laporan', methods=['GET', 'POST'])
@login_required
def laporan():
    report_user_id = _transaction_view_user_id()
    jenis_laporan = request.values.get('jenis', 'harian')
    tanggal = request.values.get('tanggal', datetime.now().strftime('%Y-%m-%d'))

    if jenis_laporan not in {'harian', 'mingguan', 'bulanan', 'tahunan'}:
        flash('Jenis periode laporan tidak valid.', 'danger')
        return redirect(url_for('main.laporan'))
    try:
        tanggal = datetime.strptime(tanggal, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        flash('Tanggal laporan tidak valid.', 'danger')
        return redirect(url_for('main.laporan'))

    if request.method == 'POST':
        if 'export_pdf' in request.form:
            return export_to_pdf(jenis_laporan, tanggal, user_id=report_user_id)
        elif 'export_excel' in request.form:
            return export_to_excel(jenis_laporan, tanggal, user_id=report_user_id)
    
    data = get_laporan_data(jenis_laporan, tanggal, user_id=report_user_id)
    return render_template('laporan.html', data=data, jenis=jenis_laporan, tanggal=tanggal)


@main_bp.route('/aktivitas-admin')
@login_required
@admin_required
def aktivitas_admin():
    owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    activities = []
    if connection:
        cursor = None
        try:
            cursor = connection.cursor(dictionary=True)
            cursor.execute(
                """SELECT user_name,user_role,action,details,created_at
                   FROM activity_logs WHERE owner_id=%s
                   ORDER BY created_at DESC,id DESC LIMIT 300""",
                (owner_id,)
            )
            activities = cursor.fetchall()
        except Error:
            current_app.logger.exception('Log aktivitas gagal dimuat.')
            flash('Log aktivitas belum dapat dimuat.', 'danger')
        finally:
            if cursor:
                cursor.close()
            connection.close()
    return render_template('admin_activity.html', activities=activities)


@main_bp.route('/admin/backup', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_backup():
    owner_id = get_account_owner_id(session['user_id'])
    if request.method == 'GET':
        return render_template('admin_backup.html')

    upload = request.files.get('backup_file')
    if not upload or not upload.filename.lower().endswith('.json'):
        flash('Pilih file backup JSON dari SICATAT.IN.', 'danger')
        return redirect(url_for('main.admin_backup'))
    if request.content_length and request.content_length > 25 * 1024 * 1024:
        flash('Ukuran file backup maksimal 25 MB.', 'danger')
        return redirect(url_for('main.admin_backup'))
    try:
        archive = json.loads(upload.stream.read(25 * 1024 * 1024 + 1).decode('utf-8'))
        if archive.get('format') != 'sicatatin-store-backup-v1' or int(archive.get('owner_id', -1)) != int(owner_id):
            raise ValueError('File backup bukan milik toko ini atau formatnya tidak dikenali.')
        if request.form.get('confirm_restore') != 'PULIHKAN':
            raise ValueError('Ketik PULIHKAN untuk mengonfirmasi proses pemulihan.')

        connection = get_db_connection()
        if not connection:
            raise RuntimeError('Database tidak dapat dihubungi.')
        cursor = connection.cursor()
        inserted = 0
        connection.start_transaction()
        # Restore is additive: existing rows are never replaced or deleted.
        # Table and column names are verified against the live schema.
        live_tables = set()
        cursor.execute('SHOW TABLES')
        live_tables = {row[0] for row in cursor.fetchall()}
        cursor.execute('SELECT username FROM users WHERE id=%s', (owner_id,))
        current_owner = cursor.fetchone()
        if not current_owner or current_owner[0] != archive.get('store_username'):
            raise ValueError('Identitas toko pada file backup tidak cocok.')
        cursor.execute('SELECT id FROM users WHERE id=%s OR owner_id=%s', (owner_id, owner_id))
        allowed_user_ids = {int(row[0]) for row in cursor.fetchall()}
        backup_tables = archive.get('tables', {})
        child_links = {'detail_transaksi': ('transaksi_id', 'transaksi'), 'purchase_items': ('purchase_id', 'purchases'), 'kas_shift_movements': ('shift_id', 'kas_shifts')}
        table_priority = {'kategori': 0, 'barang': 1, 'member': 1, 'suppliers': 1,
                          'settings': 1, 'kas_shifts': 1, 'transaksi': 1,
                          'purchases': 2, 'detail_transaksi': 3,
                          'purchase_items': 3, 'kas_shift_movements': 3,
                          'sales_returns': 4}
        for table, rows in sorted(backup_tables.items(), key=lambda item: table_priority.get(item[0], 2)):
            if table not in live_tables or not re.fullmatch(r'[A-Za-z0-9_]+', table):
                continue
            cursor.execute(f'SHOW COLUMNS FROM `{table}`')
            live_columns = {row[0] for row in cursor.fetchall()}
            columns = [key for key in (rows[0].keys() if rows else []) if key in live_columns and re.fullmatch(r'[A-Za-z0-9_]+', key)]
            if not columns:
                continue
            # Scope is checked again on every table that carries a tenant key.
            child_link = child_links.get(table)
            parent_ids = set()
            if child_link:
                parent_ids = {int(parent.get('id')) for parent in backup_tables.get(child_link[1], []) if parent.get('id') is not None}
            if 'owner_id' not in live_columns and 'user_id' not in live_columns and not child_link:
                continue
            for row in rows:
                if 'owner_id' in live_columns and (row.get('owner_id') is None or int(row['owner_id']) != int(owner_id)):
                    continue
                if 'user_id' in live_columns:
                    if row.get('user_id') is None or int(row['user_id']) not in allowed_user_ids:
                        continue
                if child_link and int(row.get(child_link[0], -1)) not in parent_ids:
                    continue
                if (
                    table == 'barang' and 'is_active' in live_columns
                    and row.get('id') is not None
                ):
                    cursor.execute(
                        """UPDATE barang SET is_active = 1
                           WHERE id = %s AND user_id = %s AND is_active = 0""",
                        (row['id'], owner_id)
                    )
                    inserted += cursor.rowcount
                values = [row.get(column) for column in columns]
                placeholders = ','.join(['%s'] * len(columns))
                names = ','.join(f'`{column}`' for column in columns)
                cursor.execute(f'INSERT IGNORE INTO `{table}` ({names}) VALUES ({placeholders})', values)
                inserted += cursor.rowcount
        connection.commit()
        cursor.close()
        connection.close()
        flash(
            f'Pemulihan selesai. {inserted} baris data toko ditambahkan atau diaktifkan kembali; '
            'data yang sudah ada tidak ditimpa.',
            'success'
        )
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError) as error:
        if 'connection' in locals() and connection:
            if 'cursor' in locals() and cursor:
                cursor.close()
            connection.close()
        flash(str(error), 'danger')
    except Exception as error:
        if 'connection' in locals() and connection:
            connection.rollback()
            connection.close()
        current_app.logger.exception('Pemulihan backup toko gagal.')
        flash(
            f'File backup gagal dipulihkan: {str(error)[:250]}. '
            'Data yang ada tidak diubah.',
            'danger'
        )
    return redirect(url_for('main.admin_backup'))


@main_bp.route('/admin/backup/download')
@login_required
@admin_required
def admin_backup_download():
    owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return redirect(url_for('main.admin_backup'))
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id,username FROM users WHERE id=%s", (owner_id,))
        owner = cursor.fetchone()
        if not owner:
            abort(404)
        cursor.execute("SELECT id FROM users WHERE id=%s OR owner_id=%s", (owner_id, owner_id))
        user_ids = [int(row['id']) for row in cursor.fetchall()]
        cursor.execute('SHOW TABLES')
        tables = [next(iter(row.values())) for row in cursor.fetchall()]
        archive_tables = {}
        parent_ids = {}
        for table in tables:
            if table in {'users', 'activity_logs'}:
                continue
            cursor.execute(f'SHOW COLUMNS FROM `{table}`')
            columns = [row['Field'] for row in cursor.fetchall()]
            if 'owner_id' in columns:
                cursor.execute(f'SELECT * FROM `{table}` WHERE owner_id=%s', (owner_id,))
            elif 'user_id' in columns:
                cursor.execute(f'SELECT * FROM `{table}` WHERE user_id IN ({','.join(['%s'] * len(user_ids))})', user_ids)
            else:
                continue
            rows = cursor.fetchall()
            archive_tables[table] = rows
            if table in {'transaksi', 'purchases', 'kas_shifts'}:
                parent_ids[table] = [row['id'] for row in rows if row.get('id') is not None]
        # Include transactional child records that have no tenant column.
        child_specs = [('detail_transaksi','transaksi_id','transaksi'), ('purchase_items','purchase_id','purchases'), ('kas_shift_movements','shift_id','kas_shifts')]
        for table, fk, parent in child_specs:
            ids = parent_ids.get(parent, [])
            if ids and table in tables:
                cursor.execute(f'SELECT * FROM `{table}` WHERE `{fk}` IN ({','.join(['%s'] * len(ids))})', ids)
                archive_tables[table] = cursor.fetchall()
        # JSON conversion preserves dates and decimals as strings.
        payload = {'format':'sicatatin-store-backup-v1','owner_id':int(owner_id),'store_username':owner['username'],'created_at':datetime.now().isoformat(timespec='seconds'),'tables':archive_tables}
        data = json.dumps(payload, ensure_ascii=False, default=str, indent=2).encode('utf-8')
        response = make_response(data)
        response.headers['Content-Type'] = 'application/json; charset=utf-8'
        response.headers['Content-Disposition'] = f'attachment; filename="backup_toko_{owner_id}_{datetime.now():%Y%m%d_%H%M%S}.json"'
        return response
    finally:
        cursor.close()
        connection.close()

@main_bp.route('/pengguna', methods=['GET', 'POST'])
@login_required
@admin_required
def pengguna():
    if request.method == 'POST':
        action = request.form.get('action')
        result = False
        
        if action == 'add':
            username = request.form.get('username', '').strip()
            password = request.form.get('password')
            nama_lengkap = request.form.get('nama_lengkap', '').strip()
            role = request.form.get('role')
            
            if not username or len(username) > 50 or not nama_lengkap or len(nama_lengkap) > 100 or not password or len(password) < 10 or len(password) > 255 or role != 'kasir':
                flash('Periksa data akun kasir. Password minimal 10 karakter.', 'danger')
            else:
                result = add_user(username, password, nama_lengkap, 'kasir', owner_id=session.get('user_id'))
            if result:
                try:
                    conn = get_db_connection()
                    if conn:
                        cur = conn.cursor()
                        cur.execute("UPDATE users SET is_active=1, active_from=NULL, active_until=NULL, duration_days=NULL WHERE username=%s AND owner_id=%s AND role='kasir'", (username, session.get('user_id')))
                        conn.commit()
                        cur.close()
                        conn.close()
                except Exception:
                    pass
                flash('Akun kasir berhasil ditambahkan dan dapat digunakan.', 'success')
            else:
                flash('Gagal menambahkan pengguna!', 'danger')
        
        elif action == 'edit':
            user_id = request.form.get('user_id')
            username = request.form.get('username')
            password = request.form.get('password')
            nama_lengkap = request.form.get('nama_lengkap')
            role = request.form.get('role')
            
            if not username or len(username) > 50 or not nama_lengkap or len(nama_lengkap) > 100 or (password and (len(password) < 10 or len(password) > 255)) or role != 'kasir':
                flash('Data akun kasir tidak valid. Password baru minimal 10 karakter.', 'danger')
            else:
                result = update_user(user_id, username, password, nama_lengkap, 'kasir', owner_id=session.get('user_id'))
            if result:
                flash('Pengguna berhasil diperbarui!', 'success')
            else:
                flash('Gagal memperbarui pengguna!', 'danger')
        
        elif action == 'delete':
            user_id = request.form.get('user_id')
            result = delete_user(user_id, owner_id=session.get('user_id'))
            if result:
                flash('Pengguna berhasil dihapus!', 'success')
            else:
                flash(
                    'Gagal menghapus pengguna. Tutup shift yang masih terbuka terlebih dahulu.',
                    'danger'
                )
        if result:
            log_action = {'add': 'create_user', 'edit': 'update_user', 'delete': 'delete_user'}.get(action, 'user_change')
            pass
        
        return redirect(url_for('main.pengguna'))
    
    user_list = get_all_users(owner_id=session.get('user_id'))
    return render_template('pengguna.html', user_list=user_list)

@main_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    current_user_id = session.get('user_id')
    user = get_user_by_id(current_user_id)
    if not user:
        if session.get('credentials_change_required'):
            session.clear()
            flash('Akun tidak ditemukan. Silakan masuk kembali.', 'danger')
            return redirect(url_for('main.login'))
        flash('Pengguna tidak ditemukan.', 'danger')
        return redirect(url_for('main.dashboard'))

    if request.method == 'POST':
        role = session.get('role')
        if role not in ('admin', 'kasir', 'umkm', 'web_admin'):
            abort(403)
        if (
            session.get('credentials_change_required')
            and not request.form.get('change_credentials')
        ):
            flash('Ubah username dan password terlebih dahulu sebelum melanjutkan.', 'warning')
            return redirect(url_for('main.profile'))

        if request.form.get('change_credentials'):
            if role not in ('admin', 'kasir', 'umkm'):
                abort(403)
            new_username = request.form.get('new_username', '').strip()
            current_password = request.form.get('current_password', '')
            new_password = request.form.get('new_password', '')
            confirm_password = request.form.get('confirm_password', '')
            if (
                not new_username or len(new_username) > 50
                or new_username == user['username']
                or len(new_password) < 10 or len(new_password) > 255
                or new_password != confirm_password
                or new_password == current_password
            ):
                flash(
                    'Username harus berbeda dari username sementara. Password baru minimal 10 karakter, berbeda dari password lama, dan kedua isian harus sama.',
                    'danger'
                )
                return redirect(url_for('main.profile'))

            connection = get_db_connection()
            if not connection:
                flash('Database tidak dapat dihubungi. Kredensial belum berubah.', 'danger')
                return redirect(url_for('main.profile'))
            cursor = connection.cursor(dictionary=True)
            cursor.execute('SELECT password FROM users WHERE id=%s', (current_user_id,))
            account = cursor.fetchone()
            valid_current, _ = verify_password(
                (account or {}).get('password'), current_password
            )
            if not valid_current:
                cursor.close()
                connection.close()
                flash('Password saat ini tidak sesuai.', 'danger')
                return redirect(url_for('main.profile'))
            try:
                cursor.execute(
                    """UPDATE users
                       SET username=%s, password=%s, must_change_credentials=0
                       WHERE id=%s""",
                    (new_username, hash_password(new_password), current_user_id)
                )
                connection.commit()
            except mysql.connector.IntegrityError:
                connection.rollback()
                cursor.close()
                connection.close()
                flash('Username tersebut sudah digunakan. Pilih username lain.', 'danger')
                return redirect(url_for('main.profile'))
            cursor.close()
            connection.close()
            session['username'] = new_username
            session.pop('credentials_change_required', None)
            session.pop('password_change_required', None)
            flash('Username dan password berhasil diperbarui.', 'success')
            return redirect(url_for('main.profile'))

        if request.form.get('change_username'):
            if role not in ('admin', 'kasir', 'umkm', 'web_admin'):
                abort(403)
            new_username = request.form.get('new_username', '').strip()
            current_password = request.form.get('current_password', '')
            if (
                not new_username or len(new_username) > 50
                or new_username == user['username']
            ):
                flash('Username baru harus berbeda dan maksimal 50 karakter.', 'danger')
                return redirect(url_for('main.profile'))
            connection = get_db_connection()
            if not connection:
                flash('Database tidak dapat dihubungi. Username belum berubah.', 'danger')
                return redirect(url_for('main.profile'))
            cursor = connection.cursor(dictionary=True)
            cursor.execute('SELECT password FROM users WHERE id=%s', (current_user_id,))
            account = cursor.fetchone()
            valid_current, _ = verify_password(
                (account or {}).get('password'), current_password
            )
            if not valid_current:
                cursor.close()
                connection.close()
                flash('Password saat ini tidak sesuai.', 'danger')
                return redirect(url_for('main.profile'))
            try:
                cursor.execute(
                    'UPDATE users SET username=%s WHERE id=%s',
                    (new_username, current_user_id)
                )
                connection.commit()
            except mysql.connector.IntegrityError:
                connection.rollback()
                cursor.close()
                connection.close()
                flash('Username tersebut sudah digunakan. Pilih username lain.', 'danger')
                return redirect(url_for('main.profile'))
            cursor.close()
            connection.close()
            session['username'] = new_username
            flash('Username berhasil diperbarui.', 'success')
            return redirect(url_for('main.profile'))

        if request.form.get('change_password'):
            connection = get_db_connection()
            if not connection:
                flash('Database tidak dapat dihubungi. Password belum berubah.', 'danger')
                return redirect(url_for('main.profile'))
            cursor = connection.cursor(dictionary=True)
            cursor.execute('SELECT password FROM users WHERE id=%s', (current_user_id,))
            account = cursor.fetchone()
            current_password = request.form.get('current_password', '')
            new_password = request.form.get('new_password', '')
            confirm_password = request.form.get('confirm_password', '')
            valid_current, _ = verify_password((account or {}).get('password'), current_password)
            if not valid_current:
                connection.close()
                pass
                flash('Password saat ini tidak sesuai.', 'danger')
                return redirect(url_for('main.profile'))
            if len(new_password) < 10 or len(new_password) > 255 or new_password != confirm_password:
                connection.close()
                flash('Password baru harus minimal 10 karakter dan kedua isian harus sama.', 'danger')
                return redirect(url_for('main.profile'))
            cursor.execute('UPDATE users SET password=%s WHERE id=%s', (hash_password(new_password), current_user_id))
            pass
            connection.commit()
            cursor.close()
            connection.close()
            session.pop('password_change_required', None)
            flash('Password berhasil diperbarui.', 'success')
            return redirect(url_for('main.profile'))
        if role == 'web_admin':
            abort(403)
        if request.form.get('remove_profile_photo') == '1':
            connection = get_db_connection()
            if not connection:
                flash('Database tidak dapat dihubungi. Foto profil belum dihapus.', 'danger')
                return redirect(url_for('main.profile'))
            cursor = None
            try:
                cursor = connection.cursor(dictionary=True)
                cursor.execute(
                    'SELECT profile_photo FROM users WHERE id = %s FOR UPDATE',
                    (current_user_id,)
                )
                account = cursor.fetchone()
                if not account:
                    flash('Akun tidak ditemukan. Foto profil belum dihapus.', 'danger')
                    connection.rollback()
                    return redirect(url_for('main.profile'))
                cursor.execute(
                    'UPDATE users SET profile_photo = NULL WHERE id = %s',
                    (current_user_id,)
                )
                connection.commit()
                session.pop('profile_photo', None)
                removed = _remove_owned_upload(
                    account.get('profile_photo'),
                    f'user_{current_user_id}_'
                )
                if removed:
                    flash('Foto profil berhasil dihapus.', 'success')
                else:
                    flash(
                        'Foto profil sudah dilepas dari akun, tetapi file gambar tidak dapat dihapus.',
                        'warning'
                    )
            except Error:
                connection.rollback()
                current_app.logger.exception('Foto profil gagal dihapus.')
                flash('Foto profil gagal dihapus. Silakan coba kembali.', 'danger')
            finally:
                if cursor:
                    cursor.close()
                connection.close()
            return redirect(url_for('main.profile'))
        if 'profile_photo' in request.files and request.files['profile_photo'].filename:
            file = request.files['profile_photo']
            filename = secure_filename(file.filename)
            upload_folder = os.path.join('static', 'uploads')
            os.makedirs(upload_folder, exist_ok=True)
            filename = f'user_{current_user_id}_{filename}'
            file.save(os.path.join(upload_folder, filename))

            try:
                connection = get_db_connection()
                if connection:
                    cursor = connection.cursor()
                    cursor.execute("UPDATE users SET profile_photo = %s WHERE id = %s", (filename, current_user_id))
                    connection.commit()
                    cursor.close()
                    connection.close()
                    session['profile_photo'] = filename
                    flash('Foto profil berhasil diperbarui.', 'success')
            except Error as e:
                print(f"Error updating profile photo: {e}")
                flash('Gagal menyimpan foto profil.', 'danger')
        else:
            flash('Pilih foto profil terlebih dahulu.', 'warning')

        return redirect(url_for('main.profile'))

    return render_template(
        'profile.html',
        user=user,
        credentials_change_required=bool(
            session.get('credentials_change_required')
            or user.get('must_change_credentials')
        )
    )


@main_bp.route('/settings', methods=['GET', 'POST'])
@login_required
@admin_required
def settings():
    owner_id = get_account_owner_id(session.get('user_id'))
    settings_data = get_store_settings(owner_id)
    connection = get_db_connection()
    if not connection:
        if request.method == 'POST':
            flash('Gagal terhubung ke database. Pengaturan belum disimpan.', 'danger')
        return render_template('settings.html', settings=settings_data)

    if request.method == 'POST':
        if request.form.get('remove_logo') == '1':
            cursor = None
            try:
                cursor = connection.cursor(dictionary=True)
                cursor.execute(
                    'SELECT logo FROM settings WHERE owner_id = %s FOR UPDATE',
                    (owner_id,)
                )
                store_settings = cursor.fetchone()
                if not store_settings or not store_settings.get('logo'):
                    connection.rollback()
                    flash('Toko belum memiliki logo untuk dihapus.', 'info')
                else:
                    cursor.execute(
                        'UPDATE settings SET logo = NULL WHERE owner_id = %s',
                        (owner_id,)
                    )
                    connection.commit()
                    removed = _remove_owned_upload(
                        store_settings['logo'],
                        f'store_{owner_id}_'
                    )
                    if removed:
                        flash('Logo toko berhasil dihapus.', 'success')
                    else:
                        flash(
                            'Logo sudah dilepas dari toko, tetapi file gambar tidak dapat dihapus.',
                            'warning'
                        )
            except Error:
                connection.rollback()
                current_app.logger.exception('Logo toko gagal dihapus.')
                flash('Logo toko gagal dihapus. Silakan coba kembali.', 'danger')
            finally:
                if cursor:
                    cursor.close()
                connection.close()
            return redirect(url_for('main.settings'))

        nama_toko = request.form.get('nama_toko', '').strip()
        alamat = request.form.get('alamat', '').strip()
        telepon = request.form.get('telepon', '').strip()
        email = request.form.get('email', '').strip()
        notification_email = request.form.get('notification_email', '').strip()
        email_notification = 1 if request.form.get('email_notification') else 0

        try:
            low_stock_threshold = int(request.form.get('low_stock_threshold', '10'))
            if low_stock_threshold < 0:
                raise ValueError
        except (TypeError, ValueError):
            connection.close()
            flash('Batas stok rendah harus berupa bilangan bulat nol atau lebih.', 'danger')
            return render_template('settings.html', settings=settings_data)

        if not nama_toko:
            connection.close()
            flash('Nama toko wajib diisi.', 'danger')
            return render_template('settings.html', settings=settings_data)

        if notification_email and (
            '@' not in notification_email
            or any(character.isspace() for character in notification_email)
            or '.' not in notification_email.rsplit('@', 1)[-1]
        ):
            connection.close()
            flash('Alamat email notifikasi tidak valid.', 'danger')
            return render_template('settings.html', settings=settings_data)
        if email_notification and not notification_email:
            connection.close()
            flash('Isi email penerima untuk mengaktifkan notifikasi stok.', 'danger')
            return render_template('settings.html', settings=settings_data)

        logo_filename = settings_data.get('logo')
        uploaded_file = request.files.get('logo')
        if uploaded_file and uploaded_file.filename:
            safe_name = secure_filename(uploaded_file.filename)
            extension = os.path.splitext(safe_name)[1].lower()
            if extension not in {'.png', '.jpg', '.jpeg', '.gif', '.webp'}:
                connection.close()
                flash('Format logo harus PNG, JPG, JPEG, GIF, atau WEBP.', 'danger')
                return render_template('settings.html', settings=settings_data)
            logo_filename = f'store_{owner_id}_{uuid.uuid4().hex}{extension}'
            upload_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'uploads')
            os.makedirs(upload_path, exist_ok=True)
            uploaded_file.save(os.path.join(upload_path, logo_filename))

        cursor = connection.cursor()
        cursor.execute("""
            INSERT INTO settings (
                owner_id, nama_toko, alamat, telepon, email, notification_email, logo,
                low_stock_threshold, email_notification
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                nama_toko = VALUES(nama_toko),
                alamat = VALUES(alamat),
                telepon = VALUES(telepon),
                email = VALUES(email),
                notification_email = VALUES(notification_email),
                logo = VALUES(logo),
                low_stock_threshold = VALUES(low_stock_threshold),
                email_notification = VALUES(email_notification)
        """, (
            owner_id, nama_toko, alamat, telepon, email, notification_email or None,
            logo_filename, low_stock_threshold, email_notification
        ))
        pass
        connection.commit()
        cursor.close()
        connection.close()
        flash('Pengaturan berhasil disimpan!', 'success')
        return redirect(url_for('main.settings'))
    
    return render_template('settings.html', settings=settings_data)

@main_bp.route('/pengaturan-struk', methods=['GET', 'POST'])
@login_required
@admin_required
def pengaturan_struk():
    owner_id = get_account_owner_id(session.get('user_id'))
    settings_data = get_store_settings(owner_id)
    connection = get_db_connection()
    if not connection:
        if request.method == 'POST':
            flash('Gagal terhubung ke database. Teks struk belum disimpan.', 'danger')
        return render_template('receipt_settings.html', settings=settings_data)

    if request.method == 'POST':
        footer_message = request.form.get('footer_message', '').strip()
        if len(footer_message) > 255:
            connection.close()
            flash('Teks penutup struk maksimal 255 karakter.', 'danger')
            return render_template('receipt_settings.html', settings=settings_data)

        cursor = connection.cursor()
        cursor.execute("""
            INSERT INTO settings (owner_id, footer_message)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE footer_message = VALUES(footer_message)
        """, (owner_id, footer_message))
        connection.commit()
        cursor.close()
        connection.close()
        flash('Teks struk berhasil disimpan.', 'success')
        return redirect(url_for('main.pengaturan_struk'))

    connection.close()
    return render_template('receipt_settings.html', settings=settings_data)

@main_bp.route('/riwayat-transaksi')
@login_required
def riwayat_transaksi():
    limit = request.args.get('limit', 50)
    transactions = get_transactions(limit, user_id=_transaction_view_user_id())
    return render_template('riwayat_transaksi.html', transactions=transactions)

@main_bp.route('/stok-barang')
@login_required
def stok_barang():
    owner_id = get_account_owner_id(session.get('user_id'))
    store_settings = get_store_settings(owner_id)
    low_stock_threshold = int(store_settings.get('low_stock_threshold', 10))
    connection = get_db_connection()
    barang_list = []
    low_stock = []
    stok_grafik = []
    total_stok = 0
    
    if connection:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT b.*, k.nama_kategori 
            FROM barang b 
            LEFT JOIN kategori k ON b.kategori_id = k.id 
            WHERE b.user_id = %s
            ORDER BY b.stok ASC
        """, (owner_id,))
        barang_list = cursor.fetchall()
        
        # Get low stock items
        low_stock = [b for b in barang_list if b['stok'] <= low_stock_threshold]
        total_stok = sum(int(barang.get('stok') or 0) for barang in barang_list)
        stok_maksimum = max((int(barang.get('stok') or 0) for barang in barang_list), default=0) or 1
        stok_grafik = sorted(
            [
                {
                    'nama_barang': barang['nama_barang'],
                    'kode_barang': barang['kode_barang'],
                    'stok': int(barang.get('stok') or 0),
                    'persentase': max(0, int(barang.get('stok') or 0)) / stok_maksimum * 100,
                }
                for barang in barang_list
            ],
            key=lambda barang: barang['stok'],
            reverse=True,
        )
        
        cursor.close()
        connection.close()
    
    return render_template(
        'stok_barang.html', barang_list=barang_list, low_stock=low_stock,
        stok_grafik=stok_grafik, total_stok=total_stok,
        low_stock_threshold=low_stock_threshold
    )

@main_bp.route('/mutasi-stok', methods=['GET', 'POST'])
@login_required
@admin_required
def mutasi_stok():
    owner_id = get_account_owner_id(session['user_id'])
    if request.method == 'POST':
        settings_data = get_store_settings(owner_id)
        threshold = int(settings_data.get('low_stock_threshold', 10))
        try:
            result = adjust_stock(
                owner_id, session['user_id'], session.get('nama_lengkap'),
                session.get('role'), request.form.get('barang_id'),
                request.form.get('direction'), request.form.get('quantity'),
                request.form.get('reason', '')
            )
            flash(
                f"Mutasi stok {result['nama_barang']} berhasil. "
                f"Stok {result['stock_before']} menjadi {result['stock_after']}.",
                'success'
            )
        except ValueError as error:
            flash(str(error), 'danger')
        except RuntimeError as error:
            flash(str(error), 'danger')
        else:
            if crossed_low_stock_threshold(
                result['stock_before'], result['stock_after'], threshold
            ):
                _send_low_stock_alert(settings_data, [{
                    'nama_barang': result['nama_barang'],
                    'stok': result['stock_after'],
                }])
        return redirect(url_for('main.mutasi_stok'))

    try:
        mutations = get_stock_mutations(owner_id)
    except RuntimeError as error:
        current_app.logger.exception('Riwayat mutasi stok gagal ditampilkan.')
        flash(str(error), 'danger')
        mutations = []
    return render_template(
        'mutasi_stok.html',
        barang_list=get_all_barang(user_id=owner_id),
        mutations=mutations,
        mutation_labels=STOCK_MUTATION_LABELS
    )

@main_bp.route('/kas-shift', methods=['GET', 'POST'])
@login_required
def kas_shift():
    if session.get('role') not in {'admin', 'kasir'}:
        abort(403)

    owner_id = get_account_owner_id(session['user_id'])
    if request.method == 'POST':
        action = request.form.get('action')
        try:
            if action == 'open':
                open_cash_shift(
                    session['user_id'], owner_id,
                    request.form.get('opening_cash', '')
                )
                flash('Shift berhasil dibuka.', 'success')
            elif action == 'close':
                result = close_cash_shift(
                    session['user_id'], owner_id,
                    request.form.get('counted_cash', '')
                )
                flash(
                    'Shift ditutup. Selisih kas: Rp '
                    f"{result['cash_difference']:,.0f}.",
                    'success'
                )
            elif action == 'movement':
                add_cash_movement(
                    session['user_id'], owner_id,
                    request.form.get('direction'),
                    request.form.get('amount', ''),
                    request.form.get('note', ''),
                    category=request.form.get('category')
                )
                flash('Kas masuk/keluar berhasil dicatat.', 'success')
            else:
                flash('Tindakan shift tidak valid.', 'danger')
        except (ValueError, RuntimeError) as error:
            flash(str(error), 'danger')
        return redirect(url_for('main.kas_shift'))

    try:
        active_shift, summary, movements, history = get_cash_shift_page_data(
            owner_id, session['user_id'], session.get('role')
        )
    except RuntimeError as error:
        flash(str(error), 'danger')
        active_shift, summary, movements, history = None, {}, [], []
    return render_template(
        'kas_shift.html', active_shift=active_shift, summary=summary,
        movements=movements, history=history
    )

@main_bp.route('/supplier', methods=['GET', 'POST'])
@login_required
@admin_required
def supplier():
    owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return redirect(url_for('main.dashboard'))

    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        if request.method == 'POST':
            action = request.form.get('action')
            name = request.form.get('name', '').strip()
            phone = request.form.get('phone', '').strip()
            address = request.form.get('address', '').strip()
            notes = request.form.get('notes', '').strip()
            if action in {'add', 'edit'} and (
                not name or len(name) > 150 or len(phone) > 50
                or len(address) > 255 or len(notes) > 255
            ):
                flash('Periksa nama dan data supplier. Nama wajib diisi.', 'danger')
            elif action == 'add':
                cursor.execute("""
                    INSERT INTO suppliers (owner_id, name, phone, address, notes)
                    VALUES (%s, %s, %s, %s, %s)
                """, (owner_id, name, phone or None, address or None, notes or None))
                connection.commit()
                flash('Supplier berhasil ditambahkan.', 'success')
            elif action == 'edit':
                try:
                    supplier_id = int(request.form.get('supplier_id', ''))
                except (TypeError, ValueError):
                    supplier_id = 0
                cursor.execute("""
                    UPDATE suppliers
                    SET name = %s, phone = %s, address = %s, notes = %s
                    WHERE id = %s AND owner_id = %s
                """, (
                    name, phone or None, address or None, notes or None,
                    supplier_id, owner_id
                ))
                if cursor.rowcount:
                    connection.commit()
                    flash('Data supplier berhasil diperbarui.', 'success')
                else:
                    connection.rollback()
                    flash('Supplier tidak ditemukan di toko ini.', 'warning')
            elif action in {'activate', 'deactivate'}:
                try:
                    supplier_id = int(request.form.get('supplier_id', ''))
                except (TypeError, ValueError):
                    supplier_id = 0
                cursor.execute("""
                    UPDATE suppliers SET is_active = %s
                    WHERE id = %s AND owner_id = %s
                """, (1 if action == 'activate' else 0, supplier_id, owner_id))
                if cursor.rowcount:
                    connection.commit()
                    flash('Status supplier berhasil diperbarui.', 'success')
                else:
                    connection.rollback()
                    flash('Supplier tidak ditemukan di toko ini.', 'warning')
            else:
                flash('Tindakan supplier tidak valid.', 'danger')
            return redirect(url_for('main.supplier'))

        cursor.execute("""
            SELECT * FROM suppliers
            WHERE owner_id = %s
            ORDER BY is_active DESC, name
        """, (owner_id,))
        suppliers = cursor.fetchall()
    except Error:
        connection.rollback()
        current_app.logger.exception('Data supplier gagal dimuat atau disimpan.')
        flash('Data supplier tidak dapat diproses. Silakan coba kembali.', 'danger')
        suppliers = []
    finally:
        if cursor:
            cursor.close()
        connection.close()
    return render_template('supplier.html', suppliers=suppliers)

@main_bp.route('/pembelian', methods=['GET', 'POST'])
@login_required
@admin_required
def pembelian():
    owner_id = get_account_owner_id(session['user_id'])
    if request.method == 'POST':
        product_ids = request.form.getlist('barang_id[]')
        quantities = request.form.getlist('jumlah[]')
        prices = request.form.getlist('harga_beli[]')
        if not (len(product_ids) == len(quantities) == len(prices)):
            flash('Baris barang pembelian tidak lengkap.', 'danger')
            return redirect(url_for('main.pembelian'))
        items = [
            {'barang_id': product_id, 'jumlah': quantity, 'harga_beli': price}
            for product_id, quantity, price in zip(product_ids, quantities, prices)
        ]
        try:
            purchase_id, total = save_purchase(
                owner_id, session['user_id'],
                request.form.get('supplier_id'), items,
                request.form.get('note', ''),
                actor_name=session.get('nama_lengkap'),
                actor_role=session.get('role'),
                payment_method=request.form.get('payment_method')
            )
            flash(
                f'Pembelian #{purchase_id} tersimpan. Stok barang telah ditambahkan '
                f'(total Rp {total:,.0f}).',
                'success'
            )
        except (ValueError, RuntimeError) as error:
            flash(str(error), 'danger')
        return redirect(url_for('main.pembelian'))

    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return redirect(url_for('main.dashboard'))
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, name FROM suppliers
            WHERE owner_id = %s AND is_active = 1
            ORDER BY name
        """, (owner_id,))
        suppliers = cursor.fetchall()
        cursor.execute("""
            SELECT p.*, s.name AS supplier_name, u.nama_lengkap AS created_by_name
            FROM purchases p
            LEFT JOIN suppliers s ON s.id = p.supplier_id
            LEFT JOIN users u ON u.id = p.created_by
            WHERE p.owner_id = %s
            ORDER BY p.created_at DESC
            LIMIT 30
        """, (owner_id,))
        purchases = cursor.fetchall()
    except Error:
        current_app.logger.exception('Riwayat pembelian gagal dimuat.')
        flash('Data pembelian tidak dapat dimuat.', 'danger')
        suppliers, purchases = [], []
    finally:
        if cursor:
            cursor.close()
        connection.close()
    return render_template(
        'pembelian.html', suppliers=suppliers, purchases=purchases,
        barang_list=get_all_barang(user_id=owner_id),
        selected_barang=request.args.get('barang_id', '')
    )

@main_bp.route('/retur-supplier', methods=['GET', 'POST'])
@login_required
def retur_supplier():
    if session.get('role') not in {'admin', 'kasir'}:
        abort(403)

    try:
        user_id = int(session['user_id'])
        owner_id = int(get_account_owner_id(user_id))
    except (TypeError, ValueError):
        abort(403)
    if request.method == 'POST':
        try:
            return_id, total = save_supplier_return(
                owner_id, user_id,
                request.form.get('supplier_id'),
                request.form.get('barang_id'),
                request.form.get('jumlah'),
                request.form.get('note', ''),
                actor_name=session.get('nama_lengkap'),
                actor_role=session.get('role')
            )
            flash(
                f'Retur #{return_id} berhasil dicatat. Stok berkurang; '
                f'nilai barang Rp {total:,.0f}.',
                'success'
            )
        except (ValueError, RuntimeError) as error:
            flash(str(error), 'danger')
        return redirect(url_for('main.retur_supplier'))

    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return redirect(url_for('main.dashboard'))
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, name FROM suppliers
            WHERE owner_id = %s AND is_active = 1
            ORDER BY name
        """, (owner_id,))
        suppliers = cursor.fetchall()
        cursor.execute("""
            SELECT id, nama_barang, kode_barang, harga_beli, stok
            FROM barang
            WHERE user_id = %s AND stok > 0
            ORDER BY nama_barang
        """, (owner_id,))
        products = cursor.fetchall()
        cursor.execute("""
            SELECT r.*, s.name AS supplier_name,
                   u.nama_lengkap AS created_by_name
            FROM supplier_returns r
            LEFT JOIN suppliers s ON s.id = r.supplier_id
            LEFT JOIN users u ON u.id = r.created_by
            WHERE r.owner_id = %s
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT 50
        """, (owner_id,))
        returns = cursor.fetchall()
    except Error:
        current_app.logger.exception('Riwayat retur supplier gagal dimuat.')
        flash('Data retur supplier tidak dapat dimuat.', 'danger')
        suppliers, products, returns = [], [], []
    finally:
        if cursor:
            cursor.close()
        connection.close()
    return render_template(
        'retur_supplier.html',
        suppliers=suppliers, products=products, returns=returns
    )


@main_bp.route('/retur-penjualan', methods=['GET', 'POST'])
@login_required
def retur_penjualan():
    if session.get('role') not in {'admin', 'kasir'}:
        abort(403)
    try:
        user_id = int(session['user_id'])
        owner_id = int(get_account_owner_id(user_id))
    except (TypeError, ValueError):
        abort(403)

    selected_id = (
        request.form.get('transaction_id', '') if request.method == 'POST'
        else request.args.get('transaction_id', '')
    ).strip()
    if request.method == 'POST':
        try:
            return_id, refund_total = save_sales_return(
                owner_id, user_id, selected_id,
                request.form.get('transaction_item_id'),
                request.form.get('quantity'),
                request.form.get('item_condition', ''),
                request.form.get('reason', ''),
                request.form.get('request_key', ''),
                actor_name=session.get('nama_lengkap'),
                actor_role=session.get('role'),
            )
            flash(
                f'Retur #{return_id} berhasil dicatat. '
                f'Pengembalian dana Rp {refund_total:,.0f}; jurnal dan stok '
                f'telah disesuaikan sesuai kondisi barang.',
                'success'
            )
        except (ValueError, RuntimeError) as error:
            flash(str(error), 'danger')
        return redirect(url_for(
            'main.retur_penjualan',
            transaction_id=selected_id if selected_id.isdecimal() else None
        ))

    connection = get_db_connection()
    if not connection:
        flash('Database tidak dapat dihubungi.', 'danger')
        return redirect(url_for('main.dashboard'))
    cursor = None
    sales, selected_transaction, items, returns = [], None, [], []
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT t.id, t.kode_transaksi, t.created_at, t.total,
                   t.metode_pembayaran, t.nama_pelanggan
            FROM transaksi t
            WHERE t.owner_id = %s AND t.status = 'selesai'
              AND EXISTS (
                  SELECT 1 FROM detail_transaksi dt
                  WHERE dt.transaksi_id = t.id
                    AND dt.jumlah > COALESCE((
                        SELECT SUM(r.quantity) FROM sales_returns r
                        WHERE r.transaction_item_id = dt.id
                    ), 0)
              )
            ORDER BY t.created_at DESC, t.id DESC
            LIMIT 100
        """, (owner_id,))
        sales = cursor.fetchall()
        if selected_id.isdecimal() and int(selected_id) > 0:
            cursor.execute("""
                SELECT id, kode_transaksi, created_at, total,
                       metode_pembayaran, nama_pelanggan
                FROM transaksi
                WHERE id = %s AND owner_id = %s AND status = 'selesai'
                LIMIT 1
            """, (int(selected_id), owner_id))
            selected_transaction = cursor.fetchone()
            if selected_transaction:
                cursor.execute("""
                    SELECT dt.id AS transaction_item_id, dt.barang_id,
                           dt.jumlah AS sold_quantity, dt.subtotal,
                           b.nama_barang, b.kode_barang,
                           COALESCE(r.returned_quantity, 0) AS returned_quantity,
                           dt.jumlah - COALESCE(r.returned_quantity, 0) AS remaining_quantity
                    FROM detail_transaksi dt
                    JOIN barang b ON b.id = dt.barang_id AND b.user_id = %s
                    LEFT JOIN (
                        SELECT transaction_item_id, SUM(quantity) AS returned_quantity
                        FROM sales_returns GROUP BY transaction_item_id
                    ) r ON r.transaction_item_id = dt.id
                    WHERE dt.transaksi_id = %s
                    ORDER BY dt.id
                """, (owner_id, selected_transaction['id']))
                items = cursor.fetchall()
                if not any(int(item['remaining_quantity'] or 0) > 0 for item in items):
                    selected_transaction = None
                    items = []
                    flash('Seluruh barang transaksi tersebut sudah diretur.', 'warning')
            elif selected_id:
                flash('Transaksi tidak ditemukan atau sudah dibatalkan.', 'warning')

        cursor.execute("""
            SELECT r.id, r.quantity, r.total_refund, r.restocked, r.reason,
                   r.created_at, t.kode_transaksi, b.nama_barang, b.kode_barang,
                   u.nama_lengkap AS created_by_name
            FROM sales_returns r
            JOIN transaksi t ON t.id = r.transaction_id
            LEFT JOIN barang b ON b.id = r.barang_id
            LEFT JOIN users u ON u.id = r.created_by
            WHERE r.owner_id = %s
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT 100
        """, (owner_id,))
        returns = cursor.fetchall()
    except Error:
        current_app.logger.exception('Data retur penjualan gagal dimuat.')
        flash('Data retur penjualan tidak dapat dimuat.', 'danger')
        sales, items, returns = [], [], []
    finally:
        if cursor:
            cursor.close()
        connection.close()

    return render_template(
        'retur_penjualan.html',
        sales=sales, selected_transaction=selected_transaction, items=items,
        returns=returns, request_key=secrets.token_urlsafe(24),
    )


@main_bp.route('/barang-terlaris')
@login_required
def barang_terlaris():
    report_user_id = _transaction_view_user_id()
    connection = get_db_connection()
    terlaris = []
    
    if connection:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT b.nama_barang, b.kode_barang, SUM(dt.jumlah) as total_terjual,
                   SUM(dt.diskon_nominal) as total_diskon,
                   SUM(dt.subtotal) as total_pendapatan
            FROM detail_transaksi dt
            JOIN barang b ON dt.barang_id = b.id
            JOIN transaksi t ON dt.transaksi_id = t.id
                        WHERE t.status = 'selesai'
                            AND t.user_id IN (SELECT id FROM users WHERE id = %s OR owner_id = %s)
            GROUP BY b.id
            ORDER BY total_terjual DESC
            LIMIT 10
        """, (report_user_id, report_user_id))
        terlaris = cursor.fetchall()
        cursor.close()
        connection.close()
    
    return render_template('barang_terlaris.html', terlaris=terlaris)

@main_bp.route('/batalkan-transaksi', methods=['POST'])
@login_required
@admin_required
def batalkan_transaksi():
    kode_transaksi = (request.form.get('kode_transaksi') or '').strip()
    if not kode_transaksi:
        flash('Kode transaksi tidak ditemukan!', 'danger')
        return redirect(url_for('main.riwayat_transaksi'))

    owner_id = get_account_owner_id(session['user_id'])
    connection = get_db_connection()
    if not connection:
        flash('Gagal terhubung ke database!', 'danger')
        return redirect(url_for('main.riwayat_transaksi'))

    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, kode_transaksi, total,
                   COALESCE(diskon_nominal, 0) AS diskon_nominal,
                   metode_pembayaran, status, nama_kasir,
                   EXISTS (
                       SELECT 1 FROM sales_returns r
                       WHERE r.transaction_id = transaksi.id
                   ) AS has_sales_returns
            FROM transaksi
            WHERE kode_transaksi = %s AND owner_id = %s
            LIMIT 1 FOR UPDATE
        """, (kode_transaksi, owner_id))
        transaction = cursor.fetchone()
        if not transaction:
            connection.rollback()
            flash('Transaksi tidak ditemukan di toko ini.', 'danger')
            return redirect(url_for('main.riwayat_transaksi'))
        if transaction.get('status') == 'batal':
            connection.rollback()
            flash('Transaksi ini sudah dibatalkan.', 'warning')
            return redirect(url_for('main.riwayat_transaksi'))
        if transaction.get('has_sales_returns'):
            connection.rollback()
            flash(
                'Transaksi yang sudah memiliki retur tidak dapat dibatalkan penuh. '
                'Gunakan pencatatan retur untuk penyesuaian berikutnya.',
                'warning'
            )
            return redirect(url_for('main.riwayat_transaksi'))

        transaction_id = transaction['id']
        cursor.execute("""
            SELECT 1 FROM umkm_pos_journal_links
            WHERE transaction_id = %s
            LIMIT 1
        """, (transaction_id,))
        has_journal_link = cursor.fetchone() is not None
        cursor.execute("""
            SELECT 1 FROM umkm_journals j
            WHERE j.source_type = 'kasir' AND j.source_id = %s
              AND j.owner_id = COALESCE(
                  (SELECT u.id FROM users u
                   WHERE u.role = 'umkm' AND u.pos_owner_id = %s
                   ORDER BY u.id LIMIT 1),
                  %s
              )
            LIMIT 1
        """, (transaction_id, owner_id, owner_id))
        has_legacy_journal = cursor.fetchone() is not None

        if has_journal_link or has_legacy_journal:
            from app.accounting import post_pos_sale_reversal_journal
            post_pos_sale_reversal_journal(
                cursor, owner_id, transaction_id,
                transaction_code=transaction.get('kode_transaksi'),
                total=transaction.get('total'),
                discount_nominal=transaction.get('diskon_nominal'),
                payment_method=transaction.get('metode_pembayaran'),
            )

        cursor.execute("""
            SELECT dt.barang_id, dt.jumlah,
                   b.nama_barang, b.kode_barang, b.stok
            FROM detail_transaksi dt
            JOIN barang b ON b.id = dt.barang_id AND b.user_id = %s
            WHERE dt.transaksi_id = %s
            FOR UPDATE
        """, (owner_id, transaction_id))
        details = cursor.fetchall()
        for detail in details or []:
            quantity = int(detail.get('jumlah') or 0)
            if quantity <= 0:
                continue
            stock_before = int(detail.get('stok') or 0)
            stock_after = stock_before + quantity
            cursor.execute("""
                UPDATE barang SET stok = %s
                WHERE id = %s AND user_id = %s
            """, (stock_after, detail['barang_id'], owner_id))
            record_stock_mutation(
                cursor, owner_id, detail['barang_id'], detail.get('nama_barang'),
                detail.get('kode_barang'), 'sale_cancellation',
                stock_before, stock_after,
                f"Pembatalan penjualan {kode_transaksi}",
                user_id=session.get('user_id'),
                user_name=session.get('nama_lengkap') or transaction.get('nama_kasir'),
                user_role='admin', reference_code=kode_transaksi
            )

        cursor.execute("""
            UPDATE transaksi SET status = 'batal'
            WHERE id = %s AND owner_id = %s AND status = 'selesai'
        """, (transaction_id, owner_id))
        if cursor.rowcount != 1:
            raise RuntimeError('Status transaksi berubah. Muat ulang halaman dan coba kembali.')
        connection.commit()
        flash(
            f'Transaksi {kode_transaksi} dibatalkan. Stok dikembalikan'
            + (' dan jurnal penyesuaian dibuat.' if (has_journal_link or has_legacy_journal) else '.'),
            'success'
        )
    except (ValueError, RuntimeError) as error:
        connection.rollback()
        flash(str(error), 'danger')
    except Error:
        connection.rollback()
        current_app.logger.exception('Pembatalan transaksi gagal disimpan.')
        flash('Transaksi tidak dapat dibatalkan. Silakan coba kembali.', 'danger')
    finally:
        if cursor:
            cursor.close()
        connection.close()
    return redirect(url_for('main.riwayat_transaksi'))


@main_bp.route('/hapus-transaksi', methods=['POST'])
@login_required
@admin_required
def hapus_transaksi():
    kode_transaksi = request.form.get('kode_transaksi')
    
    if kode_transaksi:
        connection = get_db_connection()
        if connection:
            cursor = connection.cursor()
            cursor.execute("""
                SELECT t.id
                FROM transaksi t
                WHERE t.kode_transaksi = %s
                  AND (
                      EXISTS (
                          SELECT 1 FROM umkm_pos_journal_links l
                          WHERE l.transaction_id = t.id
                      )
                      OR EXISTS (
                          SELECT 1 FROM umkm_journals j
                          WHERE j.source_type = 'kasir' AND j.source_id = t.id
                            AND j.owner_id = COALESCE(
                                (SELECT u.id FROM users u
                                 WHERE u.role = 'umkm' AND u.pos_owner_id = t.owner_id
                                 ORDER BY u.id LIMIT 1), t.owner_id
                            )
                      )
                      OR EXISTS (
                          SELECT 1 FROM sales_returns r
                          WHERE r.transaction_id = t.id
                      )
                  )
                LIMIT 1
            """, (kode_transaksi,))
            if cursor.fetchone():
                connection.rollback()
                cursor.close()
                connection.close()
                flash(
                    'Transaksi ini sudah masuk jurnal pembukuan sehingga tidak dapat dihapus. '
                    'Gunakan mekanisme pembatalan atau retur agar riwayat dan jurnal tetap seimbang.',
                    'warning'
                )
                return redirect(url_for('main.riwayat_transaksi'))
            # Hapus detail transaksi dulu
            cursor.execute("""
                DELETE dt FROM detail_transaksi dt
                JOIN transaksi t ON dt.transaksi_id = t.id
                WHERE t.kode_transaksi = %s
            """, (kode_transaksi,))
            # Hapus transaksi
            cursor.execute("DELETE FROM transaksi WHERE kode_transaksi = %s", (kode_transaksi,))
            connection.commit()
            cursor.close()
            connection.close()
            flash('Transaksi berhasil dihapus!', 'success')
        else:
            flash('Gagal terhubung ke database!', 'danger')
    else:
        flash('Kode transaksi tidak ditemukan!', 'danger')
    
    return redirect(url_for('main.riwayat_transaksi'))
