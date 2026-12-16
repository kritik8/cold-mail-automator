"""Cold Mail Automator - CLI Entrypoint.

Usage:
  python main.py generate <leads.csv_or_xlsx>
  python main.py review [--all]
  python main.py send
  python main.py status
  python main.py test-email
  python main.py analyze-resumes
"""
import sys
import os
import argparse
from datetime import datetime

# Add root to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Ensure utf-8 stdout encoding on Windows
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from src.config import load_config
from src.logger import setup_logger
from src.pdf_parser import load_resume_profiles
from src.csv_loader import load_leads_file
from src.company_research import gather_lead_context
from src.email_generator import generate_email_for_lead
from src.reviewer import run_interactive_review
from src.smtp_sender import send_approved_batch, send_test_email
from src.storage import (
    load_do_not_contact,
    load_send_history,
    save_drafts,
    load_drafts
)

# Colors
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

OK_ICON = "[OK]"
FAIL_ICON = "[X]"


def command_analyze_resumes(config):
    """Inspect and display structured profile representations of all configured resumes."""
    print(f"\n{CYAN}=== Resume Intelligence & Profiling ==={RESET}")
    profiles = load_resume_profiles(config.resumes_dir, config.config_dir)
    
    if not profiles:
        print(f"{RED}No resume PDFs found in {config.resumes_dir}!{RESET}")
        print("Please place your PDF resumes (e.g. Kritik_Jain_CV.pdf) in the 'resumes/' folder.")
        return

    for filename, prof in profiles.items():
        print(f"\n{BOLD}[{filename}]{RESET} -> {GREEN}{prof.resume_name}{RESET}")
        print(f"  Target: {prof.target_profile}")
        print(f"  Skills: {', '.join(prof.key_skills[:7])}")
        print(f"  Top Projects: {', '.join(p.split(':')[0] for p in prof.strongest_projects)}")
        print(f"  Categories: {', '.join(prof.suitable_categories)}")

    print(f"\n{GREEN}Structured resume intelligence saved to config/resumes.json{RESET}")


def command_generate(args, config, logger):
    """Generate personalized cold email drafts from input CSV/XLSX file."""
    file_path = args.file
    if not os.path.exists(file_path):
        print(f"{RED}Error: Leads file not found at '{file_path}'{RESET}")
        sys.exit(1)

    print(f"\n{CYAN}--- Loading Leads & Resumes ---{RESET}")
    do_not_contact = load_do_not_contact(config.do_not_contact_path)
    send_history = load_send_history(config.send_history_path)
    sent_emails = set(send_history.keys())

    leads, skipped = load_leads_file(
        file_path,
        do_not_contact_emails=do_not_contact,
        sent_emails=sent_emails
    )

    if skipped:
        print(f"{YELLOW}Skipped {len(skipped)} lead(s):{RESET}")
        for s in skipped[:5]:
            print(f"  • {s}")
        if len(skipped) > 5:
            print(f"  ... and {len(skipped) - 5} more.")

    if not leads:
        print(f"{YELLOW}No actionable leads found in {file_path}.{RESET}")
        return

    print(f"\n{BOLD}Loaded {len(leads)} lead(s) ready for generation.{RESET}")

    # Load resumes
    resume_profiles = load_resume_profiles(config.resumes_dir, config.config_dir)
    if not resume_profiles:
        print(f"{YELLOW}Warning: No resumes found in {config.resumes_dir}.{RESET}")
        command_analyze_resumes(config)
        resume_profiles = load_resume_profiles(config.resumes_dir, config.config_dir)

    print(f"\n{CYAN}--- Generating Email Drafts ---{RESET}")
    drafts = []

    # Check existing drafts to avoid overwriting previously approved/sent drafts
    existing_drafts = {d.email.lower(): d for d in load_drafts(config.output_json_path, config.output_csv_path)}

    for idx, lead in enumerate(leads, 1):
        # If already exists, preserve it to allow seamless resuming
        if lead.email.lower() in existing_drafts:
            prev = existing_drafts[lead.email.lower()]
            if prev.status in ["APPROVED", "SENT", "GENERATED"] and prev.body:
                print(f"[{idx}/{len(leads)}] {lead.name} @ {lead.company} -> {GREEN}Loaded Existing ({prev.selected_resume} | {prev.status}){RESET}")
                drafts.append(prev)
                continue

        print(f"[{idx}/{len(leads)}] {lead.name} @ {lead.company}...", end="", flush=True)

        # Web research if URL is available
        context = {}
        if lead.company_url or lead.job_url:
            context = gather_lead_context(lead.company_url, lead.job_url)

        draft = generate_email_for_lead(
            lead=lead,
            resume_profiles=resume_profiles,
            sender=config.sender_profile,
            company_context=context,
            model=config.llm_model,
            api_key=config.litellm_api_key,
            api_base=config.litellm_proxy_url
        )
        drafts.append(draft)
        print(f" {GREEN}{OK_ICON} Drafted ({draft.selected_resume} | Conf: {draft.confidence:.2f}){RESET}")
        
        # Incremental save
        save_drafts(drafts, config.output_csv_path, config.output_json_path)

    print(f"\n{GREEN}All {len(drafts)} drafts successfully saved to:{RESET}")
    print(f"  - {config.output_csv_path}")
    print(f"  - {config.output_json_path}")
    print(f"\nRun: {BOLD}python main.py review{RESET} to inspect and approve.")


def command_review(args, config):
    """Review generated drafts in interactive terminal mode."""
    drafts = load_drafts(config.output_json_path, config.output_csv_path)
    run_interactive_review(
        drafts,
        csv_path=config.output_csv_path,
        json_path=config.output_json_path,
        review_all=getattr(args, "all", False)
    )


def command_approve_all(config):
    """Mark all currently GENERATED drafts as APPROVED for bulk sending."""
    drafts = load_drafts(config.output_json_path, config.output_csv_path)
    if not drafts:
        print(f"{YELLOW}No drafts found.{RESET}")
        return

    approved_count = 0
    for d in drafts:
        if d.status == "GENERATED":
            d.status = "APPROVED"
            approved_count += 1

    save_drafts(drafts, config.output_csv_path, config.output_json_path)
    total_approved = sum(1 for d in drafts if d.status == "APPROVED")
    print(f"\n{GREEN}[OK] Successfully approved {approved_count} drafts. Total ready to send: {total_approved}{RESET}")


def command_send(args, config):
    """Send approved email drafts via SMTP."""
    drafts = load_drafts(config.output_json_path, config.output_csv_path)
    if not drafts:
        print(f"{YELLOW}No drafts found.{RESET}")
        print("Run 'python main.py generate <leads.csv>' first.")
        return

    send_approved_batch(drafts, config, limit=getattr(args, "limit", None))


def command_status(config):
    """Display summary of active campaign, drafts, sent history, mailboxes, and blocklist."""
    from src.storage import load_active_campaign

    drafts = load_drafts(config.output_json_path, config.output_csv_path)
    history = load_send_history(config.send_history_path)
    do_not_contact = load_do_not_contact(config.do_not_contact_path)
    active_rows = load_active_campaign(config.active_campaign_path)

    counts = {
        "GENERATED": 0,
        "APPROVED": 0,
        "REJECTED": 0,
        "SENT": 0,
        "FAILED": 0,
        "SKIPPED": 0,
        "DUPLICATE": 0
    }
    for d in drafts:
        counts[d.status] = counts.get(d.status, 0) + 1

    active_pending = sum(1 for r in active_rows if (r.get("status") or "").upper() in {"", "PENDING", "GENERATED", "APPROVED"})
    active_sent = sum(1 for r in active_rows if (r.get("status") or "").upper() == "SENT")
    active_fu_pending = sum(
        1 for r in active_rows
        if (r.get("status") or "").upper() == "SENT" and (r.get("followup_status") or "").upper() in {"", "PENDING"}
    )

    print(f"\n{CYAN}============================================================{RESET}")
    print(f"  {BOLD}COLD MAIL AUTOMATOR — SYSTEM STATUS{RESET}")
    print(f"{CYAN}============================================================{RESET}")
    print(f"Active Campaign Queue:  {len(active_rows)} total ({active_pending} pending, {active_sent} sent, {active_fu_pending} follow-up pending)")
    print(f"Output Drafts File:     {len(drafts)} ({counts['APPROVED']} approved, {counts['GENERATED']} generated)")
    print(f"------------------------------------------------------------")
    print(f"Total Sent in History:  {len(history)}")
    print(f"Do-Not-Contact List:    {len(do_not_contact)}")
    print(f"LLM Model:              {config.llm_model}")
    print(f"Daily Limits / Mailbox: {config.daily_initial_limit_per_account} initial + {config.daily_followup_limit_per_account} follow-ups ({config.followup_delay_days}-day delay)")
    print(f"Configured Mailboxes:")
    for acc in config.smtp_accounts:
        state = f"{GREEN}ACTIVE{RESET}" if acc.is_active else f"{YELLOW}NO PASSWORD IN .env{RESET}"
        print(f"  • {acc.email} [{state}]")
    print(f"{CYAN}============================================================{RESET}\n")


def main():
    parser = argparse.ArgumentParser(
        description="Personalized Cold Outreach Mailer",
        formatter_class=argparse.RawTextHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", help="Sub-commands")

    # generate
    gen_parser = subparsers.add_parser("generate", help="Generate drafts from CSV or XLSX")
    gen_parser.add_argument("file", help="Path to CSV or XLSX leads file")

    # review
    rev_parser = subparsers.add_parser("review", help="Review generated drafts interactively")
    rev_parser.add_argument("--all", action="store_true", help="Review all drafts including previously decided")

    # approve-all
    subparsers.add_parser("approve-all", help="Approve all generated drafts in bulk")

    # send
    send_parser = subparsers.add_parser("send", help="Send approved emails via SMTP")
    send_parser.add_argument("--limit", type=int, default=None, help="Maximum number of emails to send (e.g. 15)")

    # status
    subparsers.add_parser("status", help="Show system status and stats")

    # test-email
    test_parser = subparsers.add_parser("test-email", help="Send verification email(s) to TEST_EMAIL")
    test_parser.add_argument("--account", default=None, help="Specific sender email to test (default: all active)")

    # analyze-resumes
    subparsers.add_parser("analyze-resumes", help="Inspect and build resume profile representations")

    # ingest
    ingest_parser = subparsers.add_parser("ingest", help="Clean and ingest CSV/XLSX leads into data/active_campaign.csv")
    ingest_parser.add_argument("file", help="Path to raw CSV or XLSX file")
    ingest_parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    ingest_parser.add_argument("--append", action="store_true", help="Append to existing active_campaign.csv")

    # dispatch (dual-mailbox + 2-day follow-up)
    disp_parser = subparsers.add_parser("dispatch", help="Run or dry-run today's dual-mailbox batch from active_campaign.csv")
    disp_mode = disp_parser.add_mutually_exclusive_group()
    disp_mode.add_argument("--dry-run", action="store_true", help="Preview dual-mailbox queues and sample emails (default)")
    disp_mode.add_argument("--live", action="store_true", help="Send live emails via active SMTP mailboxes")
    disp_parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (default: today)")
    disp_parser.add_argument("--time", default=None, help="Optional wait-until time (HH:MM or YYYY-MM-DD HH:MM:SS)")
    disp_parser.add_argument("--initial-limit", type=int, default=None, help="Override daily initial send limit per mailbox")
    disp_parser.add_argument("--followup-limit", type=int, default=None, help="Override daily follow-up send limit per mailbox")
    disp_parser.add_argument("--sender", default=None, help="Restrict initial sends to a specific mailbox")
    disp_parser.add_argument("--min-delay", type=int, default=None, help="Override minimum jitter delay in seconds")
    disp_parser.add_argument("--max-delay", type=int, default=None, help="Override maximum jitter delay in seconds")
    disp_parser.add_argument("--phase-gap-min", type=int, default=20, help="Minimum cooldown minutes between follow-ups and initial sends")
    disp_parser.add_argument("--phase-gap-max", type=int, default=25, help="Maximum cooldown minutes between follow-ups and initial sends")
    disp_parser.add_argument("--mock", action="store_true", help="Use offline mock LLM generation")

    # find-leads
    lf_parser = subparsers.add_parser("find-leads", help="Discover fresh startup leads via YC/RSS + LiteLLM + MX check")
    lf_parser.add_argument("--source", choices=["all", "yc", "rss"], default="all")
    lf_parser.add_argument("--limit", type=int, default=15)
    lf_parser.add_argument("--no-mx", action="store_true")

    # schedule-send
    sched_parser = subparsers.add_parser("schedule-send", help="Schedule approved emails to be sent at a specific date and time")
    sched_parser.add_argument("--time", default="2026-10-15 13:30:00", help="Target execution timestamp (format: YYYY-MM-DD HH:MM:SS)")
    sched_parser.add_argument("--limit", type=int, default=None, help="Maximum number of emails to send (e.g. 15)")

    args = parser.parse_args()

    # Load configuration
    config = load_config()
    logger = setup_logger(config.logs_dir)

    if args.command == "generate":
        command_generate(args, config, logger)
    elif args.command == "review":
        command_review(args, config)
    elif args.command == "approve-all":
        command_approve_all(config)
    elif args.command == "send":
        command_send(args, config)
    elif args.command == "schedule-send":
        from src.scheduler import run_scheduled_job
        run_scheduled_job(args.time, limit=args.limit)
    elif args.command == "ingest":
        from src.clean_leads import ingest_leads_to_active_campaign, print_ingestion_summary
        summary = ingest_leads_to_active_campaign(args.file, sheet_name=args.sheet, append=args.append)
        print_ingestion_summary(summary)
    elif args.command == "dispatch":
        from src.scheduler import dispatch_active_campaign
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
            force_mock_llm=args.mock,
        )
    elif args.command == "find-leads":
        from src.lead_finder import discover_leads
        res = discover_leads(source=args.source, limit=args.limit, verify_mx=not args.no_mx)
        print(f"Discovered {res['appended_count']} new leads -> {res['output_csv']}")
    elif args.command == "status":
        command_status(config)
    elif args.command == "test-email":
        send_test_email(config, account_email=args.account)
    elif args.command == "analyze-resumes":
        command_analyze_resumes(config)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
