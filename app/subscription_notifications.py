import json
from email.message import EmailMessage

from flask import current_app
from mysql.connector import Error

from app import get_db_connection
from app.notifications import send_email_message


def _email_payload(message):
    plain_part = message.get_body(preferencelist=('plain',))
    html_part = message.get_body(preferencelist=('html',))
    if not plain_part or not html_part:
        raise ValueError('Notifikasi langganan harus memiliki format teks dan HTML.')
    return json.dumps({
        'subject': str(message['Subject']),
        'sender': str(message['From']),
        'recipient': str(message['To']),
        'plain_body': plain_part.get_content(),
        'html_body': html_part.get_content(),
    }, ensure_ascii=False)


def _email_from_payload(payload):
    details = json.loads(payload)
    message = EmailMessage()
    message['Subject'] = details['subject']
    message['From'] = details['sender']
    message['To'] = details['recipient']
    message.set_content(details['plain_body'])
    message.add_alternative(details['html_body'], subtype='html')
    return message


def _finish_notification(log_id, status, error_message=None):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database riwayat notifikasi email tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute("""
            UPDATE subscription_email_logs
            SET status=%s, last_error=%s,
                sent_at=CASE WHEN %s='sent' THEN NOW() ELSE sent_at END,
                next_attempt_at=CASE WHEN %s='failed'
                    THEN DATE_ADD(NOW(), INTERVAL 1 HOUR) ELSE NULL END
            WHERE id=%s AND status='sending'
        """, (status, error_message, status, status, log_id))
        if cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError('Status riwayat notifikasi email tidak berhasil diperbarui.')
        connection.commit()
    except Error as error:
        connection.rollback()
        raise RuntimeError('Status riwayat notifikasi email gagal disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def _deliver_notification(log_id, message):
    try:
        send_email_message(message)
    except (RuntimeError, ValueError, TypeError, ArithmeticError, KeyError) as error:
        _finish_notification(log_id, 'failed', str(error)[:1000])
        current_app.logger.exception(
            'Notifikasi langganan gagal dikirim; log_id=%s.', log_id
        )
        return 'failed'
    _finish_notification(log_id, 'sent')
    return 'sent'


def queue_subscription_notification(
    owner_id, due_on, notification_type, event_key, message
):
    payload = _email_payload(message)
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database riwayat notifikasi email tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute("""
            INSERT IGNORE INTO subscription_email_logs
                (owner_id, due_on, notification_type, event_key, recipient_email,
                 email_payload, status, attempt_count)
            VALUES (%s,%s,%s,%s,%s,%s,'sending',1)
        """, (
            owner_id, due_on, notification_type, event_key,
            str(message['To']), payload,
        ))
        if cursor.rowcount != 1:
            connection.rollback()
            return 'skipped'
        log_id = cursor.lastrowid
        connection.commit()
    except Error as error:
        connection.rollback()
        raise RuntimeError('Riwayat notifikasi email gagal dicatat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()

    return _deliver_notification(log_id, message)


def retry_subscription_notification(owner_id, log_id):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database riwayat notifikasi email tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT email_payload FROM subscription_email_logs
            WHERE id=%s AND owner_id=%s AND status='failed'
        """, (log_id, owner_id))
        record = cursor.fetchone()
        if not record:
            raise ValueError('Notifikasi gagal tidak ditemukan atau sudah diproses.')
        try:
            message = _email_from_payload(record['email_payload'])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise RuntimeError('Data email notifikasi tidak valid sehingga tidak dapat dicoba ulang.') from error

        cursor.execute("""
            UPDATE subscription_email_logs
            SET status='sending', attempt_count=attempt_count+1,
                last_error=NULL, next_attempt_at=NULL
            WHERE id=%s AND owner_id=%s AND status='failed'
        """, (log_id, owner_id))
        if cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError('Notifikasi sedang diproses oleh permintaan lain.')
        connection.commit()
    except Error as error:
        connection.rollback()
        raise RuntimeError('Notifikasi tidak dapat disiapkan untuk dicoba ulang.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()

    return _deliver_notification(log_id, message) == 'sent'
