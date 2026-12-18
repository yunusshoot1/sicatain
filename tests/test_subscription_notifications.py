import json
import unittest
from datetime import date
from unittest.mock import Mock, patch

from flask import Flask

from app.subscription_emails import build_subscription_saved_email
from app.subscription_notifications import (
    queue_subscription_notification,
    retry_subscription_notification,
)


class SubscriptionNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config['MAIL_DEFAULT_SENDER'] = 'billing@example.com'
        self.subscription = {
            'reminder_email': 'owner@example.com',
            'store_name': 'Toko Contoh',
            'nama_lengkap': 'Pemilik Toko',
            'started_on': date(2026, 1, 1),
            'due_on': date(2026, 1, 31),
            'amount': 125000,
            'period_days': 30,
        }

    @patch('app.subscription_notifications.send_email_message')
    @patch('app.subscription_notifications.get_db_connection')
    def test_notification_is_persisted_with_snapshot_before_sending(
        self, get_connection, send_email
    ):
        connection, finish_connection = Mock(), Mock()
        cursor, finish_cursor = Mock(), Mock()
        cursor.rowcount = 1
        cursor.lastrowid = 74
        finish_cursor.rowcount = 1
        connection.cursor.return_value = cursor
        finish_connection.cursor.return_value = finish_cursor
        get_connection.side_effect = [connection, finish_connection]

        with self.app.app_context():
            message = build_subscription_saved_email(
                self.subscription, was_existing=False
            )
            status = queue_subscription_notification(
                12, date(2026, 1, 31), 'subscription_saved',
                'subscription_saved:request-123', message,
            )

        self.assertEqual(status, 'sent')
        insert_call = cursor.execute.call_args
        self.assertIn('INSERT IGNORE INTO subscription_email_logs', insert_call.args[0])
        payload = json.loads(insert_call.args[1][5])
        self.assertEqual(payload['recipient'], 'owner@example.com')
        self.assertIn('Toko Contoh', payload['html_body'])
        send_email.assert_called_once_with(message)
        connection.commit.assert_called_once()
        finish_connection.commit.assert_called_once()

    @patch('app.subscription_notifications.send_email_message')
    @patch('app.subscription_notifications.get_db_connection')
    def test_duplicate_event_key_does_not_send_twice(self, get_connection, send_email):
        connection = Mock()
        cursor = Mock()
        cursor.rowcount = 0
        connection.cursor.return_value = cursor
        get_connection.return_value = connection

        with self.app.app_context():
            message = build_subscription_saved_email(
                self.subscription, was_existing=True
            )
            status = queue_subscription_notification(
                12, date(2026, 1, 31), 'subscription_saved',
                'subscription_saved:request-123', message,
            )

        self.assertEqual(status, 'skipped')
        connection.rollback.assert_called_once()
        send_email.assert_not_called()

    @patch(
        'app.subscription_notifications.send_email_message',
        side_effect=RuntimeError('SMTP unavailable'),
    )
    @patch('app.subscription_notifications.get_db_connection')
    def test_smtp_failure_is_logged_without_undoing_notification_record(
        self, get_connection, _send_email
    ):
        insert_connection, finish_connection = Mock(), Mock()
        insert_cursor, finish_cursor = Mock(), Mock()
        insert_cursor.rowcount = 1
        insert_cursor.lastrowid = 74
        finish_cursor.rowcount = 1
        insert_connection.cursor.return_value = insert_cursor
        finish_connection.cursor.return_value = finish_cursor
        get_connection.side_effect = [insert_connection, finish_connection]

        with self.app.app_context(), self.assertLogs(
            self.app.logger.name, level='ERROR'
        ):
            message = build_subscription_saved_email(
                self.subscription, was_existing=False
            )
            status = queue_subscription_notification(
                12, date(2026, 1, 31), 'subscription_saved',
                'subscription_saved:request-failed', message,
            )

        self.assertEqual(status, 'failed')
        insert_connection.commit.assert_called_once()
        self.assertEqual(
            finish_cursor.execute.call_args.args[1][0], 'failed'
        )
        finish_connection.commit.assert_called_once()

    @patch('app.subscription_notifications.send_email_message')
    @patch('app.subscription_notifications.get_db_connection')
    def test_failed_notification_can_be_retried_from_saved_payload(
        self, get_connection, send_email
    ):
        first_connection, finish_connection = Mock(), Mock()
        claim_cursor = Mock()
        claim_cursor.fetchone.return_value = {
            'email_payload': json.dumps({
                'subject': 'Pengingat',
                'sender': 'billing@example.com',
                'recipient': 'owner@example.com',
                'plain_body': 'Isi notifikasi.',
                'html_body': '<p>Isi notifikasi.</p>',
            })
        }
        claim_cursor.rowcount = 1
        claim_connection_cursor = Mock()
        claim_connection_cursor.rowcount = 1
        first_connection.cursor.return_value = claim_cursor
        finish_connection.cursor.return_value = claim_connection_cursor
        get_connection.side_effect = [first_connection, finish_connection]

        with self.app.app_context():
            sent = retry_subscription_notification(12, 74)

        self.assertTrue(sent)
        first_connection.commit.assert_called_once()
        self.assertEqual(claim_cursor.execute.call_count, 2)
        send_email.assert_called_once()
        self.assertEqual(send_email.call_args.args[0]['To'], 'owner@example.com')
        finish_connection.commit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
