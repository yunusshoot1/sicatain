import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app


def crossed_low_stock_threshold(previous_stock, current_stock, threshold):
    return previous_stock > threshold >= current_stock


def send_email_message(message):
    mail_server = current_app.config.get('MAIL_SERVER')
    mail_username = current_app.config.get('MAIL_USERNAME')
    mail_password = current_app.config.get('MAIL_PASSWORD')
    sender = current_app.config.get('MAIL_DEFAULT_SENDER') or mail_username
    use_tls = current_app.config.get('MAIL_USE_TLS', True)
    use_ssl = current_app.config.get('MAIL_USE_SSL', False)
    port = current_app.config.get('MAIL_PORT', 587)
    timeout = current_app.config.get('MAIL_TIMEOUT', 10)

    if not mail_server or not sender:
        raise RuntimeError('Server email belum dikonfigurasi.')
    if bool(mail_username) != bool(mail_password):
        raise RuntimeError('Username dan password server email harus dikonfigurasi bersama.')
    if use_tls and use_ssl:
        raise RuntimeError('Pilih salah satu: SMTP TLS atau SMTP SSL.')
    if mail_password:
        mail_password = mail_password.replace(' ', '')

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(
                mail_server, port, timeout=timeout,
                context=ssl.create_default_context()
            ) as smtp:
                if mail_username:
                    smtp.login(mail_username, mail_password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(mail_server, port, timeout=timeout) as smtp:
                if use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                if mail_username:
                    smtp.login(mail_username, mail_password)
                smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        raise RuntimeError('Email gagal dikirim melalui server SMTP.') from error

    return True


def send_low_stock_email(settings, products):
    if not products or not int(settings.get('email_notification') or 0):
        return False

    recipient = (settings.get('notification_email') or '').strip()
    if not recipient:
        raise RuntimeError('Email penerima notifikasi stok belum diatur.')

    store_name = settings.get('nama_toko') or 'Toko Anda'
    threshold = settings.get('low_stock_threshold', 10)
    message = EmailMessage()
    message['Subject'] = f'Peringatan stok rendah - {store_name}'
    message['From'] = (
        current_app.config.get('MAIL_DEFAULT_SENDER')
        or current_app.config.get('MAIL_USERNAME')
    )
    message['To'] = recipient
    message.set_content(
        f"Halo,\n\n"
        f"Produk berikut di {store_name} mencapai batas stok rendah "
        f"({threshold} unit):\n\n"
        + '\n'.join(
            f"- {product['nama_barang']}: {product['stok']} unit"
            for product in products
        )
        + '\n\nSegera periksa dan lakukan pengadaan stok.\n'
    )
    return send_email_message(message)
