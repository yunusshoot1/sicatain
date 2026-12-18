from email.message import EmailMessage
from html import escape

from flask import current_app

from app.subscriptions import (
    format_indonesian_date, format_subscription_amount, validate_reminder_email,
)


def _detail_rows(details):
    return ''.join(
        '<tr>'
        '<td style="padding:10px 12px;color:#64748b;border-bottom:1px solid #e2e8f0">'
        f'{escape(str(label))}</td>'
        '<td style="padding:10px 12px;color:#0f172a;font-weight:600;'
        f'border-bottom:1px solid #e2e8f0">{escape(str(value))}</td>'
        '</tr>'
        for label, value in details
    )


def _build_email(recipient, subject, heading, introduction, details, footer=None):
    recipient = validate_reminder_email(recipient)
    sender = (
        current_app.config.get('MAIL_DEFAULT_SENDER')
        or current_app.config.get('MAIL_USERNAME')
    )
    if not sender:
        raise RuntimeError('Alamat pengirim SMTP belum dikonfigurasi.')

    plain_lines = [heading, '', introduction]
    plain_lines.extend(f'{label}: {value}' for label, value in details)
    if footer:
        plain_lines.extend(['', footer])

    footer_html = (
        f'<p style="margin:20px 0 0;color:#475569">{escape(footer)}</p>'
        if footer else ''
    )
    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = sender
    message['To'] = recipient
    message.set_content('\n'.join(plain_lines))
    message.add_alternative(
        f"""<!doctype html>
<html lang="id">
<body style="margin:0;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#0f172a">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f1f5f9;padding:24px 12px">
    <tr><td align="center">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;background:#fff;border-radius:12px;overflow:hidden">
        <tr><td style="background:#4f46e5;padding:24px 28px;color:#fff">
          <div style="font-size:12px;letter-spacing:1px;text-transform:uppercase;opacity:.85">SICATAT.IN</div>
          <h1 style="font-size:22px;line-height:1.3;margin:10px 0 0">{escape(heading)}</h1>
        </td></tr>
        <tr><td style="padding:24px 28px">
          <p style="font-size:15px;line-height:1.6;margin:0 0 18px">{escape(introduction)}</p>
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;font-size:14px">
            {_detail_rows(details)}
          </table>
          {footer_html}
        </td></tr>
        <tr><td style="padding:16px 28px;background:#f8fafc;color:#64748b;font-size:12px">
          Email otomatis dari SICATAT.IN. Mohon tidak membalas email ini.
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>""",
        subtype='html',
    )
    return message


def build_subscription_saved_email(subscription, was_existing):
    store_name = str(subscription.get('store_name') or 'Toko').strip()
    admin_name = str(subscription.get('nama_lengkap') or 'Admin toko').strip()
    verb = 'diperbarui' if was_existing else 'dibuat'
    details = [
        ('Nama toko', store_name),
        ('Nama admin', admin_name),
        ('Mulai berlangganan', format_indonesian_date(subscription['started_on'])),
        ('Tanggal jatuh tempo', format_indonesian_date(subscription['due_on'])),
        ('Nominal tagihan', format_subscription_amount(subscription['amount'])),
        ('Periode berlangganan', f"{subscription['period_days']} hari"),
    ]
    return _build_email(
        subscription['reminder_email'],
        f'Data langganan {verb} - {store_name}',
        f'Data langganan berhasil {verb}',
        f'Data langganan SICATAT.IN untuk toko {store_name} telah berhasil {verb}.',
        details,
    )


def build_payment_reminder_email(subscription):
    subscription = {
        **subscription,
        'reminder_email': validate_reminder_email(
            subscription.get('reminder_email')
        ),
    }
    store_name = str(subscription.get('store_name') or 'Toko').strip()
    admin_name = str(subscription.get('nama_lengkap') or 'Admin toko').strip()
    payment_instructions = str(
        current_app.config.get(
            'SUBSCRIPTION_PAYMENT_INSTRUCTIONS',
            'Silakan hubungi administrator untuk mendapatkan informasi pembayaran.'
        )
    ).strip()
    contact = str(current_app.config.get('SUBSCRIPTION_ADMIN_WHATSAPP') or '').strip()
    details = [
        ('Nama toko', store_name),
        ('Nama admin', admin_name),
        ('Tanggal jatuh tempo', format_indonesian_date(subscription['due_on'])),
        ('Nominal tagihan', format_subscription_amount(subscription['amount'])),
        ('Instruksi pembayaran', payment_instructions),
    ]
    if contact:
        details.append(('Kontak Superadmin', f'WhatsApp +{contact}'))
    return _build_email(
        subscription['reminder_email'],
        f'Pengingat pembayaran langganan - {store_name}',
        'Pengingat pembayaran H-5',
        f'Masa langganan untuk toko {store_name} akan segera berakhir. '
        'Silakan lakukan pembayaran dan hubungi Superadmin untuk konfirmasi.',
        details,
    )


def build_payment_confirmation_email(subscription):
    store_name = str(subscription.get('store_name') or 'Toko').strip()
    admin_name = str(subscription.get('nama_lengkap') or 'Admin toko').strip()
    details = [
        ('Nama toko', store_name),
        ('Nama admin', admin_name),
        ('Status pembayaran', 'Berhasil dikonfirmasi'),
        ('Nominal pembayaran', format_subscription_amount(subscription['amount'])),
        ('Tanggal konfirmasi', format_indonesian_date(subscription['confirmed_on'])),
        ('Durasi perpanjangan', f"{subscription['period_days']} hari"),
        ('Mulai masa langganan baru', format_indonesian_date(subscription['new_started_on'])),
        ('Jatuh tempo baru', format_indonesian_date(subscription['new_due_on'])),
        ('Referensi pembayaran', subscription.get('payment_reference') or '—'),
    ]
    return _build_email(
        subscription['reminder_email'],
        f'Pembayaran dikonfirmasi - {store_name}',
        'Pembayaran berhasil dikonfirmasi',
        f'Masa langganan SICATAT.IN untuk toko {store_name} telah berhasil diperpanjang.',
        details,
    )
