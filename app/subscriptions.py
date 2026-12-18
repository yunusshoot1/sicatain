import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from app import get_db_connection


JAKARTA_TIMEZONE = timezone(timedelta(hours=7), name='Asia/Jakarta')
INDONESIAN_MONTHS = (
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember',
)


def jakarta_today():
    return datetime.now(JAKARTA_TIMEZONE).date()


def parse_subscription_date(value, label):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or '').strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f'{label} tidak valid.') from error


def validate_reminder_email(value):
    email = str(value or '').strip()
    if not email or len(email) > 254 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        raise ValueError('Email penerima pengingat pembayaran wajib diisi dengan alamat yang valid.')
    return email


def normalize_whatsapp_phone(value):
    digits = re.sub(r'\D', '', str(value or ''))
    if digits.startswith('00'):
        digits = digits[2:]
    if digits.startswith('0'):
        digits = '62' + digits[1:]
    elif digits.startswith('8'):
        digits = '62' + digits
    if not digits.startswith('62') or not 10 <= len(digits) <= 15:
        raise ValueError('Nomor WhatsApp harus menggunakan nomor Indonesia yang valid.')
    return digits


def validate_subscription_details(started_on, due_on, amount, period_days, phone):
    started_on = parse_subscription_date(started_on, 'Tanggal mulai')
    due_on = parse_subscription_date(due_on, 'Tanggal jatuh tempo')
    if due_on < started_on:
        raise ValueError('Tanggal jatuh tempo tidak boleh sebelum tanggal mulai.')

    try:
        amount = Decimal(str(amount or '').strip()).quantize(Decimal('0.01'))
        period_days = int(period_days)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError('Nominal tagihan dan periode harus berupa angka yang valid.') from error
    if not amount.is_finite() or amount <= 0 or amount > Decimal('9999999999.99'):
        raise ValueError('Nominal tagihan harus lebih dari nol dan tidak melebihi Rp 9.999.999.999,99.')
    if not 1 <= period_days <= 36500:
        raise ValueError('Periode berlangganan harus antara 1 sampai 36.500 hari.')

    phone = normalize_whatsapp_phone(phone) if phone else None
    return started_on, due_on, amount, period_days, phone


def subscription_is_locked(subscription, today=None):
    if not subscription or not subscription.get('due_on'):
        return False
    today = today or jakarta_today()
    due_on = parse_subscription_date(subscription['due_on'], 'Tanggal jatuh tempo')
    return due_on <= today


def subscription_state(subscription, today=None):
    today = today or jakarta_today()
    if not subscription or not subscription.get('due_on'):
        return {
            'payment_status': 'unconfigured',
            'payment_status_label': 'Belum diatur',
            'service_status_label': 'Belum diatur',
            'is_locked': False,
            'is_due_soon': False,
            'days_remaining': None,
        }

    due_on = parse_subscription_date(subscription['due_on'], 'Tanggal jatuh tempo')
    days_remaining = (due_on - today).days
    is_locked = days_remaining <= 0
    is_due_soon = 0 <= days_remaining <= 5
    if is_locked:
        payment_status = 'overdue'
        payment_status_label = 'Terlambat'
    elif subscription.get('payment_status') == 'paid' and not is_due_soon:
        payment_status = 'paid'
        payment_status_label = 'Lunas'
    else:
        payment_status = 'unpaid'
        payment_status_label = 'Belum Dibayar'

    return {
        'payment_status': payment_status,
        'payment_status_label': payment_status_label,
        'service_status_label': 'Terkunci' if is_locked else 'Aktif',
        'is_locked': is_locked,
        'is_due_soon': is_due_soon,
        'days_remaining': days_remaining,
    }


def renewed_due_date(previous_due_on, additional_days, confirmed_on=None):
    confirmed_on = confirmed_on or jakarta_today()
    previous_due_on = (
        parse_subscription_date(previous_due_on, 'Tanggal jatuh tempo')
        if previous_due_on else None
    )
    try:
        additional_days = int(additional_days)
    except (TypeError, ValueError) as error:
        raise ValueError('Durasi perpanjangan harus berupa angka hari.') from error
    if not 1 <= additional_days <= 36500:
        raise ValueError('Durasi perpanjangan harus antara 1 sampai 36.500 hari.')
    base_date = (
        previous_due_on
        if previous_due_on and previous_due_on >= confirmed_on
        else confirmed_on
    )
    try:
        return base_date + timedelta(days=additional_days)
    except OverflowError as error:
        raise ValueError('Tanggal perpanjangan melebihi batas yang valid.') from error


def format_indonesian_date(value):
    value = parse_subscription_date(value, 'Tanggal')
    return f'{value.day} {INDONESIAN_MONTHS[value.month - 1]} {value.year}'


def format_subscription_amount(value):
    amount = Decimal(str(value or 0))
    return f"Rp {format(amount, ',.0f').replace(',', '.')}"


def build_subscription_whatsapp_link(phone, store_name, due_on, amount, today=None):
    if not phone or not due_on:
        return None
    today = today or jakarta_today()
    due_on = parse_subscription_date(due_on, 'Tanggal jatuh tempo')
    days_remaining = (due_on - today).days
    date_text = format_indonesian_date(due_on)
    store_name = str(store_name or 'Pelanggan').strip()
    amount_text = format_subscription_amount(amount)
    if days_remaining <= 0:
        message = (
            f'Halo, pelanggan {store_name}.\n\n'
            f'Masa berlangganan website kasir Anda telah memasuki tanggal jatuh tempo '
            f'pada {date_text}.\n\n'
            f'Mohon segera melakukan pembayaran tagihan sebesar {amount_text} agar '
            'layanan dapat terus digunakan. Jika pembayaran belum dikonfirmasi, '
            'fitur website kasir akan terkunci sementara.\n\nTerima kasih.'
        )
    else:
        message = (
            f'Halo, pelanggan {store_name}.\n\n'
            f'Masa berlangganan website kasir Anda akan segera berakhir dalam '
            f'{days_remaining} hari, tepatnya pada {date_text}.\n\n'
            'Mohon segera melakukan pembayaran agar layanan tetap dapat digunakan '
            'tanpa gangguan.\n\nTerima kasih.'
        )
    return f'https://wa.me/{phone}?text={quote(message, safe="")}'


def build_subscription_payment_link(phone, customer_name, store_name, due_on, amount):
    phone = normalize_whatsapp_phone(phone)
    message = (
        f'Halo Admin SICATAT.IN, saya {str(customer_name or "Pemilik toko").strip()} '
        f'dari toko {str(store_name or "toko saya").strip()}.\n\n'
        f'Saya akan melakukan pembayaran tagihan berlangganan sebesar '
        f'{format_subscription_amount(amount)} yang jatuh tempo pada '
        f'{format_indonesian_date(due_on)}.\n\n'
        'Mohon informasikan metode pembayaran dan konfirmasi setelah pembayaran '
        'saya diterima. Terima kasih.'
    )
    return f'https://wa.me/{phone}?text={quote(message, safe="")}'


def get_subscription_for_owner(owner_id):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """SELECT owner_id, whatsapp_phone, started_on, due_on, amount,
                      payment_status, period_days, updated_at
               FROM subscriptions
               WHERE owner_id=%s""",
            (owner_id,)
        )
        return cursor.fetchone()
    finally:
        if cursor:
            cursor.close()
        connection.close()
