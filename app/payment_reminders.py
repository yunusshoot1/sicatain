import os
import threading
import time
from datetime import timedelta

from flask import current_app

from app import get_db_connection
from app.notifications import send_email_message
from app.subscriptions import jakarta_today
from app.subscription_emails import build_payment_reminder_email


REMINDER_TYPE = 'payment_h5'
MAX_AUTOMATIC_ATTEMPTS = 5
_scheduler_lock = threading.Lock()


def _query_candidates(query, parameters):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pengingat pembayaran tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(query, parameters)
        return cursor.fetchall()
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _get_due_candidates(today):
    due_on = today + timedelta(days=5)
    return _query_candidates("""
        SELECT u.id AS owner_id, u.username, u.nama_lengkap, s.reminder_email,
               s.due_on, s.amount,
               COALESCE(NULLIF(st.nama_toko, ''), u.nama_lengkap) AS store_name
        FROM subscriptions s
        JOIN users u ON u.id = s.owner_id
        LEFT JOIN settings st ON st.owner_id = s.owner_id
        WHERE s.due_on = %s AND s.reminder_email IS NOT NULL
          AND TRIM(s.reminder_email) <> ''
          AND u.role = 'admin' AND u.is_active = 1 AND u.deleted_at IS NULL
    """, (due_on,))


def _get_retry_candidates(today):
    return _query_candidates("""
        SELECT l.id AS reminder_log_id, u.id AS owner_id, u.username,
               u.nama_lengkap, s.reminder_email, s.due_on, s.amount,
               COALESCE(NULLIF(st.nama_toko, ''), u.nama_lengkap) AS store_name
        FROM subscription_reminder_logs l
        JOIN subscriptions s
          ON s.owner_id = l.owner_id AND s.due_on = l.due_on
        JOIN users u ON u.id = s.owner_id
        LEFT JOIN settings st ON st.owner_id = s.owner_id
        WHERE l.reminder_type = %s AND l.due_on >= %s
          AND l.attempt_count < %s
          AND (
              (l.status = 'failed' AND
               (l.next_attempt_at IS NULL OR l.next_attempt_at <= NOW()))
              OR (l.status = 'sending' AND
                  l.updated_at < DATE_SUB(NOW(), INTERVAL 15 MINUTE))
          )
          AND u.role = 'admin' AND u.is_active = 1 AND u.deleted_at IS NULL
          AND s.reminder_email IS NOT NULL AND TRIM(s.reminder_email) <> ''
    """, (REMINDER_TYPE, today, MAX_AUTOMATIC_ATTEMPTS))


def _claim_reminder(candidate, force_retry=False):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pengingat pembayaran tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            INSERT IGNORE INTO subscription_reminder_logs
                (owner_id, due_on, reminder_type, recipient_email, status, attempt_count)
            SELECT s.owner_id, s.due_on, %s, s.reminder_email, 'sending', 1
            FROM subscriptions s
            JOIN users u ON u.id = s.owner_id
            WHERE s.owner_id = %s AND s.due_on = %s
              AND s.reminder_email = %s
              AND u.role = 'admin' AND u.is_active = 1 AND u.deleted_at IS NULL
        """, (
            REMINDER_TYPE, candidate['owner_id'], candidate['due_on'],
            candidate['reminder_email']
        ))
        if cursor.rowcount == 1:
            reminder_log_id = cursor.lastrowid
            connection.commit()
            return reminder_log_id

        if force_retry:
            retry_condition = "l.status = 'failed'"
            retry_parameters = ()
        else:
            retry_condition = """(
                (l.status = 'failed' AND
                 (l.next_attempt_at IS NULL OR l.next_attempt_at <= NOW()) AND
                 l.attempt_count < %s)
                OR (l.status = 'sending' AND
                    l.updated_at < DATE_SUB(NOW(), INTERVAL 15 MINUTE) AND
                    l.attempt_count < %s)
            )"""
            retry_parameters = (
                MAX_AUTOMATIC_ATTEMPTS, MAX_AUTOMATIC_ATTEMPTS
            )
        cursor.execute(f"""
            UPDATE subscription_reminder_logs l
            JOIN subscriptions s
              ON s.owner_id = l.owner_id AND s.due_on = l.due_on
            JOIN users u ON u.id = s.owner_id
            SET l.status = 'sending', l.recipient_email = %s,
                l.attempt_count = l.attempt_count + 1,
                l.next_attempt_at = NULL, l.last_error = NULL
            WHERE l.owner_id = %s AND l.due_on = %s AND l.reminder_type = %s
              AND {retry_condition}
              AND s.reminder_email = %s
              AND u.role = 'admin' AND u.is_active = 1 AND u.deleted_at IS NULL
        """, (
            candidate['reminder_email'], candidate['owner_id'],
            candidate['due_on'], REMINDER_TYPE, *retry_parameters,
            candidate['reminder_email']
        ))
        if cursor.rowcount != 1:
            connection.rollback()
            return None

        cursor.execute("""
            SELECT id FROM subscription_reminder_logs
            WHERE owner_id = %s AND due_on = %s AND reminder_type = %s
              AND status = 'sending'
        """, (candidate['owner_id'], candidate['due_on'], REMINDER_TYPE))
        claimed = cursor.fetchone()
        if not claimed:
            connection.rollback()
            raise RuntimeError('Catatan pengingat pembayaran tidak ditemukan setelah diklaim.')
        connection.commit()
        return claimed['id']
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _finish_reminder(reminder_log_id, status, error_message=None):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database riwayat pengingat pembayaran tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute("""
            UPDATE subscription_reminder_logs
            SET status = %s, last_error = %s,
                sent_at = CASE WHEN %s = 'sent' THEN NOW() ELSE sent_at END,
                next_attempt_at = CASE WHEN %s = 'failed'
                    THEN DATE_ADD(NOW(), INTERVAL 1 HOUR) ELSE NULL END
            WHERE id = %s AND status = 'sending'
        """, (status, error_message, status, status, reminder_log_id))
        if cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError('Status riwayat pengingat pembayaran tidak berhasil diperbarui.')
        connection.commit()
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _deliver_candidate(candidate, force_retry=False):
    reminder_log_id = _claim_reminder(candidate, force_retry=force_retry)
    if reminder_log_id is None:
        return 'skipped'

    try:
        send_email_message(build_payment_reminder_email(candidate))
    except (RuntimeError, ValueError, TypeError, ArithmeticError, KeyError) as error:
        _finish_reminder(reminder_log_id, 'failed', str(error)[:1000])
        current_app.logger.exception(
            'Pengingat pembayaran gagal dikirim ke owner_id=%s.', candidate['owner_id']
        )
        return 'failed'

    _finish_reminder(reminder_log_id, 'sent')
    return 'sent'


def process_subscription_payment_reminders(today=None):
    today = today or jakarta_today()
    candidates = _get_due_candidates(today)
    candidates.extend(_get_retry_candidates(today))
    unique_candidates = {}
    for candidate in candidates:
        key = (candidate['owner_id'], candidate['due_on'])
        unique_candidates[key] = candidate

    results = {'sent': 0, 'failed': 0, 'skipped': 0}
    for candidate in unique_candidates.values():
        result = _deliver_candidate(candidate)
        results[result] += 1
    return results


def retry_subscription_payment_reminder(owner_id, reminder_log_id):
    candidates = _query_candidates("""
        SELECT l.id AS reminder_log_id, u.id AS owner_id, u.username,
               u.nama_lengkap, s.reminder_email, s.due_on, s.amount,
               COALESCE(NULLIF(st.nama_toko, ''), u.nama_lengkap) AS store_name
        FROM subscription_reminder_logs l
        JOIN subscriptions s
          ON s.owner_id = l.owner_id AND s.due_on = l.due_on
        JOIN users u ON u.id = s.owner_id
        LEFT JOIN settings st ON st.owner_id = s.owner_id
        WHERE l.id = %s AND l.owner_id = %s AND l.reminder_type = %s
          AND l.status = 'failed' AND l.due_on >= %s
          AND u.role = 'admin' AND u.is_active = 1 AND u.deleted_at IS NULL
          AND s.reminder_email IS NOT NULL AND TRIM(s.reminder_email) <> ''
    """, (reminder_log_id, owner_id, REMINDER_TYPE, jakarta_today()))
    if not candidates:
        raise ValueError('Pengingat gagal tidak ditemukan atau langganan sudah berubah.')

    result = _deliver_candidate(candidates[0], force_retry=True)
    if result == 'skipped':
        raise RuntimeError('Pengingat sedang diproses oleh worker lain.')
    return result == 'sent'


def _scheduler_loop(app):
    interval = max(60, int(app.config.get('PAYMENT_REMINDER_INTERVAL_SECONDS', 1800)))
    while True:
        try:
            with app.app_context():
                result = process_subscription_payment_reminders()
                if result['sent'] or result['failed']:
                    app.logger.info('Pemeriksaan pengingat pembayaran: %s', result)
        except Exception:
            app.logger.exception('Pemeriksaan terjadwal pengingat pembayaran gagal.')
        time.sleep(interval)


def start_subscription_reminder_scheduler(app):
    if app.testing or not app.config.get('PAYMENT_REMINDER_SCHEDULER_ENABLED', True):
        return
    if app.debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return

    with _scheduler_lock:
        thread = app.extensions.get('subscription_payment_reminder_thread')
        if thread and thread.is_alive():
            return
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(app,),
            name='subscription-payment-reminders',
            daemon=True,
        )
        app.extensions['subscription_payment_reminder_thread'] = thread
        thread.start()
