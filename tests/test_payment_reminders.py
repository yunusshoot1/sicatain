import unittest
from datetime import date
from unittest.mock import patch

from flask import Flask

from app.payment_reminders import (
    _deliver_candidate,
    _get_due_candidates,
    build_payment_reminder_email,
    process_subscription_payment_reminders,
    retry_subscription_payment_reminder,
)


class PaymentRemindersTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update({
            'MAIL_DEFAULT_SENDER': 'billing@example.com',
            'SUBSCRIPTION_PAYMENT_INSTRUCTIONS': 'Transfer ke rekening toko.',
            'SUBSCRIPTION_ADMIN_WHATSAPP': '6281234567890',
        })
        self.candidate = {
            'owner_id': 12,
            'reminder_email': 'owner@example.com',
            'due_on': date(2026, 4, 15),
            'amount': 125000,
            'store_name': 'Toko Contoh',
            'nama_lengkap': 'Pemilik Toko',
        }

    def test_reminder_email_contains_account_due_date_and_payment_details(self):
        with self.app.app_context():
            message = build_payment_reminder_email(self.candidate)

        self.assertEqual(message['To'], 'owner@example.com')
        self.assertEqual(message['From'], 'billing@example.com')
        body = message.get_body(preferencelist=('plain',)).get_content()
        self.assertIn('Pemilik Toko', body)
        self.assertIn('Toko Contoh', body)
        self.assertIn('15 April 2026', body)
        self.assertIn('Rp 125.000', body)
        self.assertIn('Transfer ke rekening toko.', body)
        self.assertIn('6281234567890', body)
        html_body = message.get_body(preferencelist=('html',)).get_content()
        self.assertIn('<html lang="id">', html_body)
        self.assertIn('Toko Contoh', html_body)

    @patch('app.payment_reminders._query_candidates', return_value=[])
    def test_due_query_targets_exactly_five_days_ahead(self, query_candidates):
        _get_due_candidates(date(2026, 4, 10))

        self.assertEqual(query_candidates.call_args.args[1], (date(2026, 4, 15),))
        self.assertIn('s.due_on = %s', query_candidates.call_args.args[0])

    @patch('app.payment_reminders.send_email_message')
    @patch('app.payment_reminders._claim_reminder', return_value=None)
    def test_existing_or_claimed_reminder_is_not_sent_again(
        self, _claim_reminder, send_email
    ):
        with self.app.app_context():
            result = _deliver_candidate(self.candidate)

        self.assertEqual(result, 'skipped')
        send_email.assert_not_called()

    @patch('app.payment_reminders._get_retry_candidates', return_value=[])
    @patch('app.payment_reminders._get_due_candidates')
    @patch('app.payment_reminders._finish_reminder')
    @patch('app.payment_reminders.send_email_message')
    @patch('app.payment_reminders._claim_reminder', return_value=41)
    def test_due_reminder_is_sent_and_recorded_once(
        self, _claim_reminder, send_email, finish_reminder,
        due_candidates, _retry_candidates
    ):
        due_candidates.return_value = [self.candidate]
        with self.app.app_context():
            result = process_subscription_payment_reminders(date(2026, 4, 10))

        self.assertEqual(result, {'sent': 1, 'failed': 0, 'skipped': 0})
        send_email.assert_called_once()
        self.assertIn('owner@example.com', send_email.call_args.args[0]['To'])
        finish_reminder.assert_called_once_with(41, 'sent')

    @patch(
        'app.payment_reminders.send_email_message',
        side_effect=RuntimeError('SMTP unavailable'),
    )
    @patch('app.payment_reminders._finish_reminder')
    @patch('app.payment_reminders._claim_reminder', return_value=41)
    def test_smtp_failure_is_recorded_for_retry(
        self, _claim_reminder, finish_reminder, _send_email
    ):
        with self.app.app_context():
            result = _deliver_candidate(self.candidate)

        self.assertEqual(result, 'failed')
        finish_reminder.assert_called_once_with(41, 'failed', 'SMTP unavailable')

    @patch('app.payment_reminders._query_candidates', return_value=[])
    def test_manual_retry_rejects_stale_due_date_after_renewal(self, query_candidates):
        with self.app.app_context(), self.assertRaisesRegex(ValueError, 'sudah berubah'):
            retry_subscription_payment_reminder(12, 41)

        self.assertIn('s.due_on = l.due_on', query_candidates.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
