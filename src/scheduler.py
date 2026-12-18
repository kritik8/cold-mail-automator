"""Dual-mailbox outreach scheduler with round-robin balancing, daily limits, jitter, and 2-day threaded follow-ups."""
import os
import sys
import time
import random
import smtplib
import argparse
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Tuple

from src.config import load_config, AppConfig
from src.models import Lead, EmailDraft, SMTPAccount
from src.pdf_parser import load_resume_profiles
from src.company_research import gather_lead_context
from src.email_generator import generate_email_for_lead, generate_followup_draft, _pick_heuristic_resume
from src.smtp_sender import (
    connect_smtp,
    send_single_draft,
    send_approved_batch,
)
from src.storage import (
    load_drafts,
    load_send_history,
    load_do_not_contact,
    is_blocked_contact,
    get_daily_send_counts,
    load_active_campaign,
    save_active_campaign,
    record_send_event,
    record_followup_event,
)
from src.logger import get_logger

logger = get_logger()

# Colors
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


def _row_to_lead(row: Dict[str, str], idx: int) -> Lead:
    return Lead(
        name=row.get("name", ""),
        email=row.get("email", ""),
        company=row.get("company", ""),
        role=row.get("role", ""),
        category=row.get("category", ""),
        company_url=row.get("company_url", ""),
        linkedin_url=row.get("linkedin_url", ""),
        job_url=row.get("job_url", ""),
        notes=row.get("notes", ""),
        source_row=idx + 1,
    )


def _is_followup_due(row: Dict[str, str], today_str: str, delay_days: int) -> bool:
    """Return True if a sent lead is due for its follow-up on today_str."""
    due_date = (row.get("followup_due_date") or "").strip()
    if due_date:
        return due_date[:10] <= today_str

    sent_at = (row.get("sent_at") or "").strip()
    if len(sent_at) >= 10:
        try:
            sent_dt = datetime.strptime(sent_at[:10], "%Y-%m-%d").date()
            today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
            return (today_dt - sent_dt).days >= delay_days
        except ValueError:
            return False
    return False


def plan_daily_batch(
    config: AppConfig,
    rows: List[Dict[str, str]],
    history: Dict[str, Dict[str, Any]],
    do_not_contact: set,
    target_date: Optional[str] = None,
    dry_run: bool = True,
    include_initial: bool = True,
    include_followups: bool = True,
    initial_limit_override: Optional[int] = None,
    followup_limit_override: Optional[int] = None,
    initial_sender: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build today's sending plan across configured mailboxes:
    - Round-robin assignment for initial outreach (up to daily_initial_limit_per_account each).
    - Exact-mailbox routing for due 2-day follow-ups (up to daily_followup_limit_per_account each).
    """
    today_str = target_date or datetime.now().strftime("%Y-%m-%d")
    today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
    followup_target_str = (today_dt + timedelta(days=config.followup_delay_days)).strftime("%Y-%m-%d")

    accounts: List[SMTPAccount] = list(config.smtp_accounts) if dry_run else list(config.active_smtp_accounts)
    if not accounts:
        accounts = list(config.smtp_accounts)

    daily_counts = get_daily_send_counts(history, today_str, default_sender=config.smtp_username)
    rem_initial: Dict[str, int] = {}
    rem_followup: Dict[str, int] = {}
    for acc in accounts:
        em_low = acc.email.lower()
        used = daily_counts.get(em_low, {"initial": 0, "followup": 0})
        init_cap = initial_limit_override if initial_limit_override is not None else acc.daily_initial_limit
        fu_cap = followup_limit_override if followup_limit_override is not None else acc.daily_followup_limit
        rem_initial[em_low] = max(0, init_cap - used["initial"])
        rem_followup[em_low] = max(0, fu_cap - used["followup"])

    queued_initial: List[Tuple[int, str]] = []   # (row_index, sender_email)
    queued_followups: List[Tuple[int, str]] = [] # (row_index, sender_email)

    # 1. Schedule due 2-day follow-ups strictly from the exact original sender mailbox
    if include_followups:
        for idx, row in enumerate(rows):
            email_low = (row.get("email") or "").strip().lower()
            if not email_low or is_blocked_contact(email_low, do_not_contact):
                continue

            status = (row.get("status") or "").strip().upper()
            fu_status = (row.get("followup_status") or "").strip().upper()
            if status != "SENT" or fu_status in {"SENT", "SKIPPED", "REPLIED"}:
                continue
            if any((row.get(flag) or "").strip().lower() in {"yes", "true", "1"} for flag in ["replied", "bounced", "unsubscribed"]):
                continue
            if not _is_followup_due(row, today_str, config.followup_delay_days):
                continue

            hist_rec = history.get(email_low, {})
            orig_sender = (row.get("sender_email") or hist_rec.get("sender_email") or config.smtp_username).strip().lower()
            if orig_sender not in rem_followup:
                # If original sender isn't active in live mode, skip rather than switching mailboxes
                logger.warning(f"Follow-up for {email_low} requires original mailbox '{orig_sender}', which is inactive; skipping.")
                continue
            if rem_followup[orig_sender] <= 0:
                continue

            # Backfill message_id from history if missing on row
            if not row.get("message_id") and hist_rec.get("message_id"):
                row["message_id"] = hist_rec["message_id"]
            if not row.get("sender_email"):
                row["sender_email"] = orig_sender

            rem_followup[orig_sender] -= 1
            queued_followups.append((idx, orig_sender))

    # 2. Schedule initial sends via round-robin across accounts (or restricted to initial_sender)
    if include_initial and accounts:
        initial_pool = accounts
        if initial_sender:
            target_sender = initial_sender.strip().lower()
            initial_pool = [a for a in accounts if a.email.lower() == target_sender]
            if not initial_pool:
                raise ValueError(f"Requested initial sender '{initial_sender}' is not configured or active.")

        rr_cursor = 0
        num_accounts = len(initial_pool)

        for idx, row in enumerate(rows):
            email_low = (row.get("email") or "").strip().lower()
            if not email_low:
                continue
            status = (row.get("status") or "").strip().upper()
            if status not in {"", "PENDING", "GENERATED", "APPROVED"}:
                continue
            if email_low in history or is_blocked_contact(email_low, do_not_contact):
                continue

            # Find next account with remaining initial quota in round-robin order
            chosen_sender: Optional[str] = None
            for offset in range(num_accounts):
                candidate = initial_pool[(rr_cursor + offset) % num_accounts].email.lower()
                if rem_initial.get(candidate, 0) > 0:
                    chosen_sender = candidate
                    rr_cursor = (rr_cursor + offset + 1) % num_accounts
                    break

            if not chosen_sender:
                break

            rem_initial[chosen_sender] -= 1
            queued_initial.append((idx, chosen_sender))

    return {
        "date": today_str,
        "followup_due_date_for_new": followup_target_str,
        "accounts": accounts,
        "daily_counts": daily_counts,
        "remaining_initial": rem_initial,
        "remaining_followup": rem_followup,
        "queued_initial": queued_initial,
        "queued_followups": queued_followups,
    }


def ensure_drafts_generated(
    rows: List[Dict[str, str]],
    plan: Dict[str, Any],
    config: AppConfig,
    use_web_research: bool = False,
    force_mock_llm: bool = False,
) -> None:
    """Populate personalized initial and follow-up email copy for queued rows that lack drafts."""
    resume_profiles = load_resume_profiles(config.resumes_dir, config.config_dir)
    model_name = "mock" if force_mock_llm else config.llm_model
    fu_due_date = plan["followup_due_date_for_new"]

    for idx, sender_email in plan["queued_initial"]:
        row = rows[idx]
        row["sender_email"] = sender_email
        if not row.get("followup_due_date"):
            row["followup_due_date"] = fu_due_date

        needs_initial = not (row.get("subject") and row.get("body") and row.get("selected_resume"))
        needs_followup = not (row.get("followup_subject") and row.get("followup_body"))

        if needs_initial:
            lead = _row_to_lead(row, idx)
            context = {}
            if use_web_research and (lead.company_url or lead.job_url):
                context = gather_lead_context(lead.company_url, lead.job_url)

            draft = generate_email_for_lead(
                lead=lead,
                resume_profiles=resume_profiles,
                sender=config.sender_profile,
                company_context=context,
                model=model_name,
                api_key=None if force_mock_llm else config.litellm_api_key,
                api_base=None if force_mock_llm else config.litellm_proxy_url,
                sender_email_override=sender_email,
            )
            row["selected_resume"] = draft.selected_resume
            row["resume_reason"] = draft.resume_reason
            row["subject"] = draft.subject
            row["body"] = draft.body
            row["followup_subject"] = draft.followup_subject or f"Re: {draft.subject}"
            row["followup_body"] = draft.followup_body or ""
            if (row.get("status") or "").upper() in {"", "PENDING"}:
                row["status"] = "GENERATED"
        elif needs_followup:
            fu_subj, fu_body = generate_followup_draft(
                name=row.get("name", ""),
                company=row.get("company", ""),
                role=row.get("role", ""),
                original_subject=row.get("subject", ""),
                sender=config.sender_profile,
                sender_email_override=sender_email,
                variant_idx=idx,
            )
            row["followup_subject"] = fu_subj
            row["followup_body"] = fu_body

        if not row.get("selected_resume"):
            row["selected_resume"] = _pick_heuristic_resume(_row_to_lead(row, idx), resume_profiles)

    for idx, sender_email in plan["queued_followups"]:
        row = rows[idx]
        if not (row.get("followup_subject") and row.get("followup_body")):
            fu_subj, fu_body = generate_followup_draft(
                name=row.get("name", ""),
                company=row.get("company", ""),
                role=row.get("role", ""),
                original_subject=row.get("subject") or f"Engineering opportunities at {row.get('company', '')}",
                sender=config.sender_profile,
                sender_email_override=sender_email,
                variant_idx=idx,
            )
            row["followup_subject"] = fu_subj
            row["followup_body"] = fu_body


def _print_dry_run_report(
    rows: List[Dict[str, str]],
    plan: Dict[str, Any],
    config: AppConfig,
    min_delay: int,
    max_delay: int,
) -> None:
    """Display comprehensive dual-mailbox dry-run queue, sample emails, and 2-day follow-up schedule."""
    today_str = plan["date"]
    fu_due = plan["followup_due_date_for_new"]
    accounts: List[SMTPAccount] = plan["accounts"]

    print(f"\n{CYAN}{'=' * 72}{RESET}")
    print(f"  {BOLD}DUAL-MAILBOX CAMPAIGN DISPATCHER — DRY RUN ({today_str}){RESET}")
    print(f"{CYAN}{'=' * 72}{RESET}")
    print(f"Active Campaign File: {config.active_campaign_path}")
    print(f"Per-Account Daily Cap: {config.daily_initial_limit_per_account} initial + {config.daily_followup_limit_per_account} follow-ups "
          f"({config.daily_initial_limit_per_account + config.daily_followup_limit_per_account}/account, "
          f"{(config.daily_initial_limit_per_account + config.daily_followup_limit_per_account) * len(accounts)} total/day)")
    print(f"Follow-up Delay:       {config.followup_delay_days} days (new sends today -> follow-up due {fu_due})")
    print(f"Send Jitter:           {min_delay}s - {max_delay}s ({min_delay/60:.1f} - {max_delay/60:.1f} min) random delay")
    print()

    for acc in accounts:
        em = acc.email.lower()
        pw_state = f"{GREEN}READY (password set){RESET}" if acc.is_active else f"{YELLOW}PENDING PASSWORD (add SMTP_PASSWORD_2 to .env){RESET}"
        init_q = [idx for idx, s in plan["queued_initial"] if s == em]
        fu_q = [idx for idx, s in plan["queued_followups"] if s == em]
        print(f"  Mailbox: {BOLD}{acc.email}{RESET} [{pw_state}]")
        print(f"    Queued Initial: {len(init_q)} | Queued 2-Day Follow-ups: {len(fu_q)}")

    # Per-mailbox detailed queues
    for acc in accounts:
        em = acc.email.lower()
        init_items = [(i, rows[i]) for i, s in plan["queued_initial"] if s == em]
        fu_items = [(i, rows[i]) for i, s in plan["queued_followups"] if s == em]

        print(f"\n{CYAN}--- Queued for {acc.email} ({len(init_items)} initial, {len(fu_items)} follow-ups) ---{RESET}")
        if not init_items and not fu_items:
            print(f"  {DIM}(No emails queued for this mailbox today){RESET}")
        for pos, (_ridx, r) in enumerate(init_items, 1):
            print(
                f"  [INIT {pos:02d}] {BOLD}{r['company']}{RESET} | {r['name']} <{r['email']}> "
                f"| Resume: {r['selected_resume']} | Follow-up Due: {r.get('followup_due_date', fu_due)}"
            )
        for pos, (_ridx, r) in enumerate(fu_items, 1):
            print(
                f"  [F/U  {pos:02d}] {BOLD}{r['company']}{RESET} | {r['name']} <{r['email']}> "
                f"| Thread In-Reply-To: {r.get('message_id') or '(new thread if missing)'}"
            )

    # Sample generated emails (one per mailbox)
    print(f"\n{CYAN}{'=' * 72}{RESET}")
    print(f"  {BOLD}SAMPLE GENERATED EMAILS & 2-DAY FOLLOW-UP SCHEDULE{RESET}")
    print(f"{CYAN}{'=' * 72}{RESET}")

    for acc in accounts:
        em = acc.email.lower()
        sample_pair = next(((i, rows[i]) for i, s in plan["queued_initial"] if s == em), None)
        if not sample_pair:
            continue
        _ridx, sample = sample_pair
        print(f"\n{BOLD}[Sample Initial Email from {acc.email}]{RESET}")
        print(f"  To:            {sample['name']} <{sample['email']}> ({sample['company']})")
        print(f"  Role:          {sample.get('role') or 'Engineering'}")
        print(f"  Resume:        {sample.get('selected_resume')}")
        print(f"  Subject:       {sample.get('subject')}")
        print(f"  2-Day F/U Due: {sample.get('followup_due_date')} (will send strictly from {acc.email} with In-Reply-To)")
        print(f"  --- Body ---\n{sample.get('body')}\n")
        print(f"  --- Scheduled 2-Day Follow-up ({sample.get('followup_due_date')}) ---")
        print(f"  From:       {acc.email}")
        print(f"  Subject:    {sample.get('followup_subject')}")
        print(f"  Body:\n{sample.get('followup_body')}\n")

    total_init = len(plan["queued_initial"])
    total_fu = len(plan["queued_followups"])
    print(f"{CYAN}{'=' * 72}{RESET}")
    print(f"Total Queued Today: {BOLD}{total_init} initial + {total_fu} follow-ups = {total_init + total_fu} emails{RESET}")
    print(f"{CYAN}{'=' * 72}{RESET}\n")


def dispatch_active_campaign(
    dry_run: bool = True,
    target_date: Optional[str] = None,
    target_time: Optional[str] = None,
    initial_limit: Optional[int] = None,
    followup_limit: Optional[int] = None,
    initial_sender: Optional[str] = None,
    min_delay: Optional[int] = None,
    max_delay: Optional[int] = None,
    phase_gap_min: int = 20,
    phase_gap_max: int = 25,
    skip_initial: bool = False,
    skip_followups: bool = False,
    use_web_research: bool = False,
    force_mock_llm: bool = False,
    save_generated: Optional[bool] = None,
) -> Dict[str, Any]:
    """Run or simulate today's dual-mailbox batch from data/active_campaign.csv."""
    config = load_config()
    actual_min = min_delay if min_delay is not None else config.min_delay_seconds
    actual_max = max_delay if max_delay is not None else config.max_delay_seconds
    if actual_min > actual_max:
        actual_min, actual_max = actual_max, actual_min

    # Optional scheduled wait before dispatching
    if target_time:
        today_prefix = target_date or datetime.now().strftime("%Y-%m-%d")
        if len(target_time.strip()) <= 5 and ":" in target_time:
            target_dt = datetime.strptime(f"{today_prefix} {target_time.strip()}:00", "%Y-%m-%d %H:%M:%S")
        else:
            target_dt = datetime.strptime(target_time.strip(), "%Y-%m-%d %H:%M:%S")
        remaining = (target_dt - datetime.now()).total_seconds()
        if remaining > 0:
            print(f"{YELLOW}Waiting until {target_dt} ({int(remaining)}s)...{RESET}")
            while True:
                rem = (target_dt - datetime.now()).total_seconds()
                if rem <= 0:
                    break
                time.sleep(min(30, rem))

    rows = load_active_campaign(config.active_campaign_path)
    if not rows:
        print(f"{YELLOW}No leads found in {config.active_campaign_path}. Run 'python -m src.clean_leads <file>' first.{RESET}")
        return {"initial_sent": 0, "followup_sent": 0, "total_queued": 0}

    history = load_send_history(config.send_history_path)
    do_not_contact = load_do_not_contact(config.do_not_contact_path)

    # Warn if live mode requested while any configured account lacks a password
    if not dry_run:
        inactive = [a.email for a in config.smtp_accounts if not a.is_active]
        if inactive:
            print(f"{YELLOW}[WARN] Skipping inactive mailbox(es) with missing password in .env: {', '.join(inactive)}{RESET}")
        if not config.active_smtp_accounts:
            raise ValueError("No active SMTP accounts with passwords configured in .env.")

    plan = plan_daily_batch(
        config=config,
        rows=rows,
        history=history,
        do_not_contact=do_not_contact,
        target_date=target_date,
        dry_run=dry_run,
        include_initial=not skip_initial,
        include_followups=not skip_followups,
        initial_limit_override=initial_limit,
        followup_limit_override=followup_limit,
        initial_sender=initial_sender,
    )

    ensure_drafts_generated(
        rows=rows,
        plan=plan,
        config=config,
        use_web_research=use_web_research,
        force_mock_llm=force_mock_llm,
    )

    should_save = (not dry_run) if save_generated is None else save_generated
    if should_save:
        save_active_campaign(rows, config.active_campaign_path)

    if dry_run:
        _print_dry_run_report(rows, plan, config, actual_min, actual_max)
        if plan["queued_followups"] and plan["queued_initial"]:
            print(f"Phase Cooldown Gap:    {phase_gap_min}-{phase_gap_max} minutes between follow-up batch and first-touch batch\n")
        return {
            "dry_run": True,
            "date": plan["date"],
            "initial_queued": len(plan["queued_initial"]),
            "followup_queued": len(plan["queued_followups"]),
            "total_queued": len(plan["queued_initial"]) + len(plan["queued_followups"]),
            "initial_sent": 0,
            "followup_sent": 0,
        }

    # Live Mode: connect to each needed active account
    needed_emails = {s for _, s in plan["queued_initial"]} | {s for _, s in plan["queued_followups"]}
    servers: Dict[str, smtplib.SMTP] = {}
    account_map: Dict[str, SMTPAccount] = {}

    def _connect_needed(target_emails: set) -> None:
        for acc in config.active_smtp_accounts:
            em = acc.email.lower()
            account_map[em] = acc
            if em in target_emails and em not in servers:
                try:
                    servers[em] = connect_smtp(config, account=acc)
                except Exception as e:
                    print(f"{RED}[ERROR] Failed SMTP login for {acc.email}: {e}{RESET}")
                    logger.error(f"Failed SMTP login for {acc.email}: {e}")

    def _close_all_servers() -> None:
        for srv in list(servers.values()):
            try:
                srv.quit()
            except Exception:
                pass
        servers.clear()

    fu_queue: List[Tuple[str, int, str]] = [("FOLLOWUP", idx, s) for idx, s in plan["queued_followups"]]
    init_queue: List[Tuple[str, int, str]] = [("INITIAL", idx, s) for idx, s in plan["queued_initial"]]
    total_queued = len(fu_queue) + len(init_queue)
    mx_cache: Dict[str, bool] = {}

    def _has_valid_mx(email_addr: str) -> bool:
        if "@" not in email_addr:
            return False
        dom = email_addr.split("@", 1)[1].strip().lower()
        if dom in mx_cache:
            return mx_cache[dom]
        try:
            import dns.resolver
            ans = dns.resolver.resolve(dom, "MX", lifetime=3.0)
            mx_cache[dom] = len(ans) > 0
        except ImportError:
            mx_cache[dom] = True
        except Exception as exc:
            exc_name = type(exc).__name__
            if exc_name in {"NXDOMAIN", "NoAnswer", "NoNameservers"}:
                mx_cache[dom] = False
            else:
                mx_cache[dom] = True
        return mx_cache[dom]

    stats = {
        "dry_run": False,
        "date": plan["date"],
        "total_queued": total_queued,
        "initial_sent": 0,
        "followup_sent": 0,
        "failed": 0,
    }

    def _process_phase(phase_items: List[Tuple[str, int, str]], global_offset: int) -> None:
        if not phase_items:
            return
        _connect_needed({s for _, _, s in phase_items})
        exhausted_mailboxes: set = set()
        for local_pos, (kind, row_idx, sender_em) in enumerate(phase_items, 1):
            pos = global_offset + local_pos
            row = rows[row_idx]
            acc = account_map.get(sender_em)
            if sender_em in exhausted_mailboxes:
                print(f"[{pos}/{total_queued}] {YELLOW}Skipping {row['email']} ({sender_em} reached daily Gmail limit; kept pending).{RESET}")
                continue
            if not acc or sender_em not in servers:
                print(f"[{pos}/{total_queued}] {YELLOW}Skipping {row['email']} (mailbox {sender_em} unavailable).{RESET}")
                continue
            if not _has_valid_mx(row.get("email", "")):
                print(f"[{pos}/{total_queued}] {YELLOW}Skipping {row['email']} (domain has no DNS MX record — bounce protection).{RESET}")
                row["bounced"] = "yes"
                if kind == "INITIAL":
                    row["status"] = "SKIPPED"
                else:
                    row["followup_status"] = "SKIPPED"
                save_active_campaign(rows, config.active_campaign_path)
                continue

            if kind == "INITIAL":
                latest_hist = load_send_history(config.send_history_path)
                if row["email"].strip().lower() in latest_hist:
                    row["status"] = "DUPLICATE"
                    save_active_campaign(rows, config.active_campaign_path)
                    continue

                draft = EmailDraft(
                    email=row["email"],
                    name=row["name"],
                    company=row["company"],
                    role=row.get("role", ""),
                    subject=row["subject"],
                    body=row["body"],
                    selected_resume=row["selected_resume"],
                    resume_reason=row.get("resume_reason", ""),
                    sender_email=acc.email,
                    status="APPROVED",
                )
                in_reply_to = None
                references = None
            else:
                draft = EmailDraft(
                    email=row["email"],
                    name=row["name"],
                    company=row["company"],
                    role=row.get("role", ""),
                    subject=row["followup_subject"],
                    body=row["followup_body"],
                    selected_resume=row.get("selected_resume", ""),
                    resume_reason=row.get("resume_reason", ""),
                    sender_email=acc.email,
                    status="APPROVED",
                )
                orig_mid = (row.get("message_id") or "").strip() or None
                in_reply_to = orig_mid
                references = orig_mid

            print(f"[{pos}/{total_queued}] [{kind}] [{acc.email}] -> {row['name']} <{row['email']}> @ {row['company']}...", end="", flush=True)
            srv = servers.get(sender_em)
            success, msg_id, err = send_single_draft(
                draft=draft,
                config=config,
                server=srv,
                account=acc,
                in_reply_to=in_reply_to,
                references=references,
                attach_resume=bool(draft.selected_resume),
            )
            if not success and err and any(k in err.lower() for k in ["connect", "closed", "broken pipe", "timeout", "reset", "abort", "getaddrinfo", "11001"]):
                try:
                    if srv:
                        srv.quit()
                except Exception:
                    pass
                try:
                    srv = connect_smtp(config, account=acc)
                    servers[sender_em] = srv
                    success, msg_id, err = send_single_draft(
                        draft=draft,
                        config=config,
                        server=srv,
                        account=acc,
                        in_reply_to=in_reply_to,
                        references=references,
                        attach_resume=bool(draft.selected_resume),
                    )
                except Exception as reconn_e:
                    err = str(reconn_e)

            now_iso = datetime.now().isoformat()
            if success:
                print(f" {GREEN}[OK]{RESET}")
                if kind == "INITIAL":
                    stats["initial_sent"] += 1
                    row["status"] = "SENT"
                    row["sender_email"] = acc.email
                    row["sent_at"] = now_iso
                    row["message_id"] = msg_id or ""
                    row["followup_due_date"] = (datetime.now().date() + timedelta(days=config.followup_delay_days)).strftime("%Y-%m-%d")
                    row["followup_status"] = "PENDING"
                    record_send_event(config.send_history_path, row["email"], {
                        "recipient_name": row["name"],
                        "company": row["company"],
                        "role": row.get("role", ""),
                        "subject": row["subject"],
                        "selected_resume": row["selected_resume"],
                        "sender_email": acc.email,
                        "sent_at": now_iso,
                        "message_id": msg_id or "",
                        "followup_due_date": row["followup_due_date"],
                        "followup_1_status": "PENDING",
                        "status": "SENT",
                    })
                else:
                    stats["followup_sent"] += 1
                    row["followup_status"] = "SENT"
                    row["followup_sent_at"] = now_iso
                    row["followup_message_id"] = msg_id or ""
                    record_followup_event(config.send_history_path, row["email"], {
                        "followup_1_status": "SENT",
                        "followup_1_sent_at": now_iso,
                        "followup_1_subject": row["followup_subject"],
                        "followup_1_message_id": msg_id or "",
                        "followup_1_sender_email": acc.email,
                    })
            else:
                err_low = (err or "").lower()
                if "5.4.5" in err_low or "daily user sending limit" in err_low:
                    exhausted_mailboxes.add(sender_em)
                    print(f" {YELLOW}[DAILY LIMIT REACHED for {acc.email} — keeping {row['email']} pending]{RESET}")
                    logger.warning(f"Daily Gmail limit reached for {acc.email}; pausing further sends from this mailbox.")
                else:
                    stats["failed"] += 1
                    print(f" {RED}[FAILED: {err}]{RESET}")
                    if kind == "INITIAL":
                        row["status"] = "FAILED"
                    else:
                        row["followup_status"] = "FAILED"
                    logger.error(f"Failed {kind} to {row['email']} via {acc.email}: {err}")

            save_active_campaign(rows, config.active_campaign_path)

            if local_pos < len(phase_items):
                delay = random.uniform(actual_min, actual_max)
                print(f"  {DIM}Waiting {delay:.1f}s ({delay/60:.1f}m) jitter before next send...{RESET}")
                time.sleep(delay)

    try:
        if fu_queue:
            print(f"\n{CYAN}--- Phase 1: Sending {len(fu_queue)} Due Follow-up Email(s) ---{RESET}")
            _process_phase(fu_queue, global_offset=0)
            _close_all_servers()

        if fu_queue and init_queue and phase_gap_max > 0:
            gap_lo = min(phase_gap_min, phase_gap_max)
            gap_hi = max(phase_gap_min, phase_gap_max)
            gap_sec = random.uniform(gap_lo * 60, gap_hi * 60)
            print(f"\n{YELLOW}[PHASE GAP] Follow-up batch finished. Waiting {gap_sec/60:.1f} minutes before first-touch outreach...{RESET}")
            logger.info(f"Phase gap cooldown: sleeping {gap_sec:.1f}s ({gap_sec/60:.1f}m) between follow-ups and initial sends.")
            time.sleep(gap_sec)

        if init_queue:
            print(f"\n{CYAN}--- Phase 2: Sending {len(init_queue)} First-Touch Email(s) ---{RESET}")
            _process_phase(init_queue, global_offset=len(fu_queue))
    finally:
        _close_all_servers()

    print(f"\n{CYAN}{'=' * 62}{RESET}")
    print(f"Batch Complete: {GREEN}{stats['initial_sent']} Initial{RESET} | {GREEN}{stats['followup_sent']} Follow-ups{RESET} | {RED}{stats['failed']} Failed{RESET}")
    print(f"{CYAN}{'=' * 62}{RESET}")
    return stats


def run_scheduled_job(target_time_str: str = "2026-09-25 09:30:00", limit: Optional[int] = None) -> None:
    """Wait until target_time and automatically dispatch approved drafts from output/generated_emails."""
    config = load_config()
    target_dt = datetime.strptime(target_time_str, "%Y-%m-%d %H:%M:%S")
    now = datetime.now()
    diff_seconds = (target_dt - now).total_seconds()

    print(f"\n{CYAN}============================================================{RESET}")
    print(f"  {BOLD}COLD MAIL AUTOMATOR - SCHEDULED SEND DISPATCHER{RESET}")
    print(f"{CYAN}============================================================{RESET}")
    print(f"Scheduled Execution Time: {BOLD}{target_dt.strftime('%A, %d %B %Y at %I:%M %p')}{RESET}")
    print(f"Current Local Time:       {now.strftime('%A, %d %B %Y at %I:%M %p')}")
    if limit:
        print(f"Batch Limit:              {BOLD}{limit} emails{RESET}")

    if diff_seconds > 0:
        while True:
            remaining = (target_dt - datetime.now()).total_seconds()
            if remaining <= 0:
                break
            time.sleep(min(60, remaining))

    logger.info(f"Target schedule time {target_dt} reached. Dispatching approved outreach emails.")
    drafts = load_drafts(config.output_json_path, config.output_csv_path)
    send_approved_batch(drafts, config, limit=limit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Dual-mailbox outreach scheduler with 2-day threaded follow-ups.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Simulate batch and print queue + sample emails (default)")
    mode_group.add_argument("--live", action="store_true", help="Send live emails via configured SMTP accounts")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (default: today)")
    parser.add_argument("--time", type=str, default=None, help="Optional wait-until time (HH:MM or YYYY-MM-DD HH:MM:SS)")
    parser.add_argument("--initial-limit", type=int, default=None, help="Override daily initial send limit per mailbox")
    parser.add_argument("--followup-limit", type=int, default=None, help="Override daily follow-up send limit per mailbox")
    parser.add_argument("--sender", type=str, default=None, help="Restrict initial sends to a specific mailbox (e.g. jkritik8@gmail.com)")
    parser.add_argument("--min-delay", type=int, default=None, help="Override minimum jitter delay in seconds")
    parser.add_argument("--max-delay", type=int, default=None, help="Override maximum jitter delay in seconds")
    parser.add_argument("--phase-gap-min", type=int, default=20, help="Minimum cooldown minutes between follow-ups and initial sends (default: 20)")
    parser.add_argument("--phase-gap-max", type=int, default=25, help="Maximum cooldown minutes between follow-ups and initial sends (default: 25)")
    parser.add_argument("--skip-initial", action="store_true", help="Skip initial cold emails")
    parser.add_argument("--skip-followups", action="store_true", help="Skip due 2-day follow-up emails")
    parser.add_argument("--research", action="store_true", help="Fetch public company website context during generation")
    parser.add_argument("--mock", action="store_true", help="Force deterministic offline draft generation without LLM API calls")
    args = parser.parse_args()

    dispatch_active_campaign(
        dry_run=not args.live,
        target_date=args.date,
        target_time=args.time,
        initial_limit=args.initial_limit,
        followup_limit=args.followup_limit,
        initial_sender=args.sender,
        min_delay=args.min_delay,
        max_delay=args.max_delay,
        phase_gap_min=args.phase_gap_min,
        phase_gap_max=args.phase_gap_max,
        skip_initial=args.skip_initial,
        skip_followups=args.skip_followups,
        use_web_research=args.research,
        force_mock_llm=args.mock,
    )
