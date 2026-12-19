import smtplib
import socket
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email


class Command(BaseCommand):
    help = 'Send a diagnostic test email through the configured OyoPasal SMTP/Django mail backend.'

    def add_arguments(self, parser):
        parser.add_argument(
            'recipient_email',
            type=str,
            help='Destination email address to receive the OyoPasal SMTP test email.',
        )

    def handle(self, *args, **options):
        recipient = str(options['recipient_email'] or '').strip()
        try:
            validate_email(recipient)
        except ValidationError as exc:
            raise CommandError(f"Invalid recipient email address '{recipient}': {exc}")

        sender = getattr(settings, 'DEFAULT_FROM_EMAIL', 'OyoPasal <support@oyopasal.com>')
        backend = getattr(settings, 'EMAIL_BACKEND', '')
        host = getattr(settings, 'EMAIL_HOST', '')
        port = getattr(settings, 'EMAIL_PORT', '')
        use_ssl = getattr(settings, 'EMAIL_USE_SSL', False)
        use_tls = getattr(settings, 'EMAIL_USE_TLS', False)
        host_user = getattr(settings, 'EMAIL_HOST_USER', '')
        timeout = getattr(settings, 'EMAIL_TIMEOUT', 15)

        self.stdout.write(
            f"Testing email delivery -> backend={backend}, host={host}:{port}, "
            f"ssl={use_ssl}, tls={use_tls}, user={host_user}, from={sender}, timeout={timeout}s"
        )

        subject = 'OyoPasal SMTP Test Email'
        text_body = (
            'Hello from OyoPasal!\n\n'
            'This is an automated diagnostic message confirming live email delivery via support@oyopasal.com.\n'
        )
        html_body = (
            '<div style="font-family:Arial,sans-serif;padding:20px;border:1px solid #e2e8f0;border-radius:10px;">'
            '<h2 style="color:#059669;margin-top:0;">OyoPasal SMTP Verification</h2>'
            '<p>This diagnostic test email confirms that OyoPasal outgoing mail is properly configured.</p>'
            '</div>'
        )

        try:
            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=sender,
                to=[recipient],
            )
            msg.attach_alternative(html_body, 'text/html')
            sent_count = msg.send(fail_silently=False)
            if sent_count < 1:
                raise CommandError(f'Email backend returned {sent_count} messages sent to {recipient}.')
            self.stdout.write(
                self.style.SUCCESS(
                    f"SUCCESS: Test email sent cleanly from '{sender}' to '{recipient}' via {backend}."
                )
            )
        except smtplib.SMTPAuthenticationError as exc:
            msg = f"SMTP authentication failed for user '{host_user}' on {host}:{port}: {exc}"
            self.stderr.write(self.style.ERROR(msg))
            raise CommandError(msg)
        except (smtplib.SMTPException, socket.timeout, TimeoutError, OSError) as exc:
            msg = f"SMTP connection/delivery error on {host}:{port} (ssl={use_ssl}, tls={use_tls}): {exc}"
            self.stderr.write(self.style.ERROR(msg))
            raise CommandError(msg)
        except Exception as exc:
            msg = f"Unexpected email delivery error: {exc}"
            self.stderr.write(self.style.ERROR(msg))
            raise CommandError(msg)
