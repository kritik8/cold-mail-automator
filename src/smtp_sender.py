"""SMTP email sender with TLS, attachments, dual-mailbox support, threading, and duplicate safety."""
import os
import re
import html
import smtplib
import time
import random
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.utils import formataddr, make_msgid, formatdate
from datetime import datetime
from typing import List, Optional, Tuple, Dict
from src.config import AppConfig
from src.models import EmailDraft, SMTPAccount
from src.storage import record_send_event, save_drafts, load_send_history
from src.logger import get_logger

logger = get_logger()

# ANSI Color Codes
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


def build_mime_message(
    sender_name: str,
    sender_email: str,
    recipient_email: str,
    recipient_name: str,
    subject: str,
    body: str,
    attachment_path: Optional[str] = None,
    attachment_display_name: str = "Kritik_Jain_Resume.pdf",
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
    reply_to: Optional[str] = None,
) -> Tuple[MIMEMultipart, str]:
    """Build a multi-part MIME email message with optional resume PDF attachment, threading headers, and HTML hyperlink support."""
    msg = MIMEMultipart("mixed")
    domain = sender_email.split("@", 1)[1] if "@" in sender_email else None
    msg_id = make_msgid(domain=domain)
    msg["Message-ID"] = msg_id
    msg["Date"] = formatdate(localtime=True)
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = formataddr((recipient_name, recipient_email))
    msg["Reply-To"] = reply_to or sender_email
    msg["Subject"] = subject

    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to
    elif references:
        msg["References"] = references

    # Create alternative container for plain text and HTML
    alt_part = MIMEMultipart("alternative")

    # Plain text body fallback: convert markdown links [Text](URL) -> Text (URL)
    plain_body = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1 (\2)', body)
    alt_part.attach(MIMEText(plain_body, "plain", "utf-8"))

    # HTML body: convert markdown links [Text](URL) -> <a href="URL">Text</a>
    escaped_body = html.escape(body)
    html_body_content = re.sub(
        r'\[([^\]]+)\]\(([^)]+)\)',
        r'<a href="\2" style="color: #0b57d0; text-decoration: underline;">\1</a>',
        escaped_body
    )
    html_lines = html_body_content.split("\n")
    html_formatted = "<br>".join(html_lines)
    full_html = f"""<html>
<head></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; font-size: 14px; line-height: 1.5; color: #222222;">
<div>{html_formatted}</div>
</body>
</html>"""
    alt_part.attach(MIMEText(full_html, "html", "utf-8"))

    msg.attach(alt_part)

    # Attach PDF resume if provided
    if attachment_path:
        if not os.path.exists(attachment_path):
            raise FileNotFoundError(f"Resume file not found at: {attachment_path}")

        with open(attachment_path, "rb") as f:
            pdf_bytes = f.read()

        part = MIMEApplication(pdf_bytes, _subtype="pdf")
        part.add_header("Content-Disposition", "attachment", filename=attachment_display_name)
        msg.attach(part)

    return msg, msg_id


def connect_smtp(config: AppConfig, account: Optional[SMTPAccount] = None) -> smtplib.SMTP:
    """Establish authenticated connection to SMTP server for a specific account or primary config."""
    host = account.host if account else config.smtp_host
    port = account.port if account else config.smtp_port
    username = account.email if account else config.smtp_username
    password = account.password if account else config.smtp_password
    use_ssl = account.use_ssl if account else config.smtp_use_ssl
    use_tls = account.use_tls if account else config.smtp_use_tls

    if not password:
        raise ValueError(f"SMTP password is not set in .env for '{username}'.")

    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
        if use_tls:
            server.starttls()

    server.login(username, password)
    return server


def send_single_draft(
    draft: EmailDraft,
    config: AppConfig,
    server: Optional[smtplib.SMTP] = None,
    account: Optional[SMTPAccount] = None,
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
    attach_resume: bool = True,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Send an individual email draft from a specified SMTPAccount (or primary config).
    Returns: (success_bool, message_id_or_none, error_str_or_none)
    """
    sender_email = account.email if account else config.smtp_username
    resume_path: Optional[str] = None
    if attach_resume and draft.selected_resume:
        candidate_path = os.path.join(config.resumes_dir, draft.selected_resume)
        if not os.path.exists(candidate_path):
            return False, None, f"Selected resume '{draft.selected_resume}' not found on disk at {candidate_path}"
        resume_path = candidate_path

    display_attachment_name = f"{config.sender_profile.name.replace(' ', '_')}_Resume.pdf"

    try:
        mime_msg, msg_id = build_mime_message(
            sender_name=config.sender_profile.name,
            sender_email=sender_email,
            recipient_email=draft.email,
            recipient_name=draft.name,
            subject=draft.subject,
            body=draft.body,
            attachment_path=resume_path,
            attachment_display_name=display_attachment_name,
            in_reply_to=in_reply_to,
            references=references,
            reply_to=sender_email,
        )

        should_close = False
        if server is None:
            server = connect_smtp(config, account=account)
            should_close = True

        server.sendmail(sender_email, [draft.email], mime_msg.as_string())

        if should_close:
            server.quit()

        return True, msg_id, None
    except Exception as e:
        return False, None, str(e)


def send_test_email(config: AppConfig, account_email: Optional[str] = None) -> bool:
    """Send a test email to TEST_EMAIL from the specified account or all active accounts."""
    accounts = config.active_smtp_accounts
    if account_email:
        acc = config.get_smtp_account(account_email)
        if not acc:
            print(f"{RED}Account '{account_email}' not found in configuration.{RESET}")
            return False
        accounts = [acc]

    if not accounts:
        print(f"{RED}No active SMTP accounts with passwords configured in .env.{RESET}")
        return False

    sample_resume = next(
        (f for f in sorted(os.listdir(config.resumes_dir)) if f.lower().endswith(".pdf")),
        ""
    ) if os.path.exists(config.resumes_dir) else ""

    all_ok = True
    for acc in accounts:
        print(f"\n{CYAN}--- Testing SMTP Connection ({acc.email}) ---{RESET}")
        print(f"Host: {acc.host}:{acc.port}")
        print(f"User: {acc.email}")
        print(f"Target Test Email: {config.test_email}")

        test_draft = EmailDraft(
            email=config.test_email,
            name=config.sender_profile.name,
            company="Test Outreach",
            role="Test Role",
            subject=f"[Test] Cold Mail Automator — SMTP Verification ({acc.email})",
            body=(
                f"Hello {config.sender_profile.name},\n\n"
                f"This is a test outreach verification email sent from {acc.email}.\n"
                f"If you received this with the attached resume, your SMTP credentials and PDF attachments are functioning properly.\n\n"
                f"{config.sender_profile.default_signature}"
            ),
            selected_resume=sample_resume,
            resume_reason="SMTP configuration testing",
            sender_email=acc.email,
            status="APPROVED"
        )

        try:
            print("Connecting to SMTP server...")
            success, msg_id, err = send_single_draft(
                test_draft,
                config,
                account=acc,
                attach_resume=bool(sample_resume),
            )
            if success:
                print(f"{GREEN}[OK] Test email sent from {acc.email} to {config.test_email}! (Message ID: {msg_id}){RESET}")
                logger.info(f"Test email sent successfully from {acc.email} to {config.test_email}")
            else:
                print(f"{RED}[FAILED] Test email failed for {acc.email}: {err}{RESET}")
                logger.error(f"Test email failed for {acc.email}: {err}")
                all_ok = False
        except Exception as e:
            print(f"{RED}[FAILED] SMTP Connection Error for {acc.email}: {e}{RESET}")
            logger.error(f"SMTP verification exception for {acc.email}: {e}")
            all_ok = False

    return all_ok


def send_approved_batch(drafts: List[EmailDraft], config: AppConfig, limit: Optional[int] = None) -> None:
    """Send all drafts marked as APPROVED across active mailboxes via round-robin with conservative delays."""
    approved_drafts = [d for d in drafts if d.status == "APPROVED"]

    if not approved_drafts:
        print(f"\n{YELLOW}No APPROVED drafts found to send.{RESET}")
        print("Run 'python main.py review' or 'python main.py approve-all' to inspect and approve drafts first.")
        return

    active_accounts = config.active_smtp_accounts
    if not active_accounts:
        print(f"\n{RED}No active SMTP accounts have passwords configured in .env.{RESET}")
        return

    max_count = limit if limit is not None and limit > 0 else config.max_emails_per_run
    to_send = approved_drafts[:max_count]
    print(f"\n{CYAN}============================================================{RESET}")
    print(f"  {BOLD}OUTREACH SENDER: {len(to_send)} approved email(s) queued (Limit: {max_count}){RESET}")
    print(f"  Pacing: {config.min_delay_seconds}s - {config.max_delay_seconds}s randomized delay")
    print(f"  Active Accounts ({len(active_accounts)}): {', '.join(a.email for a in active_accounts)}")
    print(f"{CYAN}============================================================{RESET}")

    servers: Dict[str, Optional[smtplib.SMTP]] = {}
    for acc in active_accounts:
        try:
            servers[acc.email] = connect_smtp(config, account=acc)
        except Exception as e:
            print(f"\n{RED}Failed to authenticate {acc.email}: {e}{RESET}")
            servers[acc.email] = None

    usable_accounts = [acc for acc in active_accounts if servers.get(acc.email) is not None]
    if not usable_accounts:
        print(f"{RED}No SMTP accounts could authenticate. Aborting batch.{RESET}")
        return

    sent_count = 0
    failed_count = 0

    try:
        for idx, draft in enumerate(to_send, 1):
            history = load_send_history(config.send_history_path)
            if draft.email.lower() in history:
                print(f"[{idx}/{len(to_send)}] {YELLOW}Skipping {draft.email} (already sent in previous run).{RESET}")
                draft.status = "DUPLICATE"
                save_drafts(drafts, config.output_csv_path, config.output_json_path)
                continue

            # Round-robin mailbox selection (or respect pre-assigned sender if active)
            acc = None
            if draft.sender_email:
                acc = next((a for a in usable_accounts if a.email.lower() == draft.sender_email.lower()), None)
            if acc is None:
                acc = usable_accounts[(idx - 1) % len(usable_accounts)]

            print(f"[{idx}/{len(to_send)}] [{acc.email}] Sending to {BOLD}{draft.name}{RESET} <{draft.email}> @ {draft.company}...", end="", flush=True)

            success = False
            msg_id = None
            err = None
            for _attempt in range(2):
                try:
                    srv = servers.get(acc.email)
                    if srv is None:
                        srv = connect_smtp(config, account=acc)
                        servers[acc.email] = srv
                    success, msg_id, err = send_single_draft(draft, config, server=srv, account=acc)
                    if success:
                        break
                    if err and any(discon in err.lower() for discon in ["connect", "closed", "broken pipe", "timeout", "reset", "abort", "getaddrinfo", "11001"]):
                        try:
                            srv.quit()
                        except Exception:
                            pass
                        srv = connect_smtp(config, account=acc)
                        servers[acc.email] = srv
                        success, msg_id, err = send_single_draft(draft, config, server=srv, account=acc)
                        if success:
                            break
                except Exception as e:
                    err = str(e)
                    try:
                        servers[acc.email] = connect_smtp(config, account=acc)
                    except Exception:
                        servers[acc.email] = None

            now_str = datetime.now().isoformat()
            if success:
                draft.status = "SENT"
                draft.sender_email = acc.email
                draft.message_id = msg_id
                draft.sent_at = now_str
                draft.error_message = None
                sent_count += 1
                print(f" {GREEN}[OK] SENT{RESET}")
                logger.info(f"Sent email to {draft.email} ({draft.company}) via {acc.email}")

                record_send_event(config.send_history_path, draft.email, {
                    "recipient_name": draft.name,
                    "company": draft.company,
                    "role": draft.role,
                    "subject": draft.subject,
                    "selected_resume": draft.selected_resume,
                    "sender_email": acc.email,
                    "sent_at": now_str,
                    "message_id": msg_id,
                    "status": "SENT"
                })
            else:
                draft.status = "FAILED"
                draft.error_message = err
                failed_count += 1
                print(f" {RED}[FAILED] ({err}){RESET}")
                logger.error(f"Failed to send to {draft.email} via {acc.email}: {err}")

            save_drafts(drafts, config.output_csv_path, config.output_json_path)

            if idx < len(to_send):
                delay = random.randint(config.min_delay_seconds, config.max_delay_seconds)
                print(f"  {DIM}Waiting {delay}s before next email...{RESET}")
                time.sleep(delay)

    finally:
        for srv in servers.values():
            if srv is not None:
                try:
                    srv.quit()
                except Exception:
                    pass

    print(f"\n{CYAN}============================================================{RESET}")
    print(f"Sending batch finished: {GREEN}{sent_count} Sent{RESET} | {RED}{failed_count} Failed{RESET}")
    print(f"{CYAN}============================================================{RESET}")
