"""Data cleaner, normalizer, and active campaign ingestion pipeline for CSV/XLSX leads."""
import os
import re
import csv
import argparse
import pandas as pd
from typing import List, Dict, Tuple, Set, Optional, Any

from src.config import load_config
from src.csv_loader import is_valid_email, read_tabular_leads
from src.storage import (
    load_do_not_contact,
    is_blocked_contact,
    load_send_history,
    load_active_campaign,
    save_active_campaign,
    ACTIVE_CAMPAIGN_COLUMNS,
)
from src.logger import get_logger

logger = get_logger()

EMAIL_REGEX = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')


def extract_name_from_email_or_url(email: str, url: str = "") -> str:
    """Infer clean human full name from email prefix, domain, or LinkedIn URL."""
    known_email_names = {
        "hjain2@atlassian.com": "Himanshu Jain",
        "phasija@atlassian.com": "Prateek Hasija",
        "aayushar@qti.qualcomm.com": "Aayush Sharma",
        "v-huskhan@microsoft.com": "Hussain Khan",
        "v-kramtenki@microsoft.com": "Kiran Kumar",
        "ashwini.nair@sigmoidanalytics.com": "Ashwini Nair",
        "pavitra.deshpande@sigmoidanalytics.com": "Pavitra Deshpande",
        "aishwarya.g@servicenow.com": "Aishwarya Raj",
        "skathuria1@wayfair.com": "Siddharth Kathuria",
        "uzma.tabassum@walmart.com": "Uzma Tabassum",
        "ksingh@sumologic.com": "Krishna Pratap Singh",
        "shivansh.s@greyorange.com": "Shivansh Srivastava",
        "tanupriya10000@gmail.com": "Tanu Priya",
        "tanu.priya@aisensy.com": "Tanu Priya",
        "mohammed.imranullah@jiostar.com": "Mohammed Imranullah",
        "prerana.venugopalan@airtelbank.com": "Prerana Venugopalan",
        "kanika.pal@airtelbank.com": "Kanika Pal",
        "rbehera@zetainteractive.com": "Raseswaree Chinmayee Behera",
        "sudha.rangavajhula@dpworld.com": "Sudha Rangavajhula",
        "srivastavas@cars24.com": "Siddhant Srivastava",
        "anushka.agarwal@1mg.com": "Anushka Agarwal",
        "amrin.anjum0551@cientra.com": "Amrin Anjum",
        "sherin@deepmostai.com": "Sherin",
        "abhishekc1607@gmail.com": "Abhishek Chourasia",
        "rashmi@seisei.ai": "Rashmi Singh",
        "aditya@qapilot.com": "Aditya Challa",
        "girish@enumerate.ai": "Girish Kumar",
        "neeta@moleculeai.net": "Neeta Singal",
        "bshekar@iitb.ac.in": "Bharath Shekar",
        "saifee@rampp.ai": "Huzefa Saifee",
    }
    if email.lower() in known_email_names:
        return known_email_names[email.lower()]

    if url and "linkedin.com/in/" in url:
        slug = url.split("linkedin.com/in/")[1].split("/")[0].split("?")[0]
        clean_slug = re.sub(r'-[0-9a-fA-F]{6,}$', '', slug)
        clean_slug = re.sub(r'-[0-9]{4,}$', '', clean_slug)
        words = clean_slug.replace('-', ' ').replace('_', ' ').split()
        if words and not any(w in clean_slug.lower() for w in ["activity", "post"]):
            return " ".join(w.capitalize() for w in words if not w.isdigit())

    prefix = email.split('@')[0]
    prefix = re.sub(r'^[vV]-', '', prefix)
    parts = re.split(r'[._-]', prefix)
    parts = [re.sub(r'\d+', '', p).capitalize() for p in parts if re.sub(r'\d+', '', p)]
    if parts:
        return " ".join(parts)
    return "Hiring Team"


def clean_company_name(comp: str, email: str = "") -> str:
    """Normalize known company names and derive fallback from email domain."""
    comp = (comp or "").strip()
    if not comp and email and "@" in email:
        domain = email.split('@')[1].split('.')[0]
        comp = domain.capitalize()

    mapping = {
        "Microsofthyd": "Microsoft",
        "MicrosoftNoida": "Microsoft",
        "Airtel Bank": "Airtel Payments Bank",
        "Cientra": "Cientra",
        "TATA 1MG": "Tata 1mg",
        "JioHotstar": "JioCinema / Disney+ Hotstar",
        "SigMoid": "Sigmoid Analytics",
        "Servicenow": "ServiceNow",
        "SumoLogic": "Sumo Logic",
        "AI Sensy": "AiSensy",
        "Researchify Labs": "Researchify",
        "Actalyst.ai": "Actalyst",
        "DexyAI": "Dexy AI",
        "GoCodeo": "GoCodeo",
        "Deepmost Innovations": "Deepmost AI",
        "SyntX by OrangeCat": "SyntX",
        "Word Works Ai": "Word Works AI",
    }
    return mapping.get(comp, comp)


def _clean_cell(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def ingest_leads_to_active_campaign(
    input_path: str,
    active_campaign_path: Optional[str] = None,
    send_history_path: Optional[str] = None,
    do_not_contact_path: Optional[str] = None,
    sheet_name: Optional[str] = None,
    append: bool = False,
) -> Dict[str, Any]:
    """
    Read a CSV or XLSX leads file, normalize and clean leads, deduplicate,
    filter against send_history.json and do_not_contact.txt, and write data/active_campaign.csv.
    """
    cfg = load_config()
    active_path = active_campaign_path or cfg.active_campaign_path
    history_path = send_history_path or cfg.send_history_path
    dnc_path = do_not_contact_path or cfg.do_not_contact_path

    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input leads file not found: {input_path}")

    df = read_tabular_leads(input_path, sheet_name=sheet_name)

    history = load_send_history(history_path)
    sent_emails = set(history.keys())
    do_not_contact = load_do_not_contact(dnc_path)

    existing_rows: List[Dict[str, str]] = []
    seen_emails: Set[str] = set()
    if append and os.path.exists(active_path):
        existing_rows = load_active_campaign(active_path)
        for r in existing_rows:
            if r.get("email"):
                seen_emails.add(r["email"].strip().lower())

    stats: Dict[str, Any] = {
        "input_path": input_path,
        "output_path": active_path,
        "total_rows_read": 0,
        "summary_rows_ignored": 0,
        "invalid_emails_skipped": 0,
        "duplicates_removed": 0,
        "already_sent_skipped": 0,
        "do_not_contact_skipped": 0,
        "final_ready_count": 0,
        "skipped_details": [],
    }

    clean_rows: List[Dict[str, str]] = list(existing_rows)

    for idx, row in df.iterrows():
        email = _clean_cell(row.get("email", "")).lower()
        name = _clean_cell(row.get("name", ""))
        company = _clean_cell(row.get("company", ""))
        role = _clean_cell(row.get("role", ""))
        category = _clean_cell(row.get("category", ""))
        company_url = _clean_cell(row.get("company_url", ""))
        linkedin_url = _clean_cell(row.get("linkedin_url", ""))
        job_url = _clean_cell(row.get("job_url", ""))
        notes = _clean_cell(row.get("notes", ""))

        # Ignore footer/summary rows such as "Total | 50" with no email
        sno_val = _clean_cell(row.get("sno", "")).lower()
        if not email and (
            not company
            or company.lower() == "total"
            or name.lower() == "total"
            or sno_val == "total"
        ):
            stats["summary_rows_ignored"] += 1
            continue

        stats["total_rows_read"] += 1

        if not is_valid_email(email):
            stats["invalid_emails_skipped"] += 1
            stats["skipped_details"].append(f"Row {idx + 2}: Invalid email '{email}'")
            continue

        company = clean_company_name(company, email)
        if not name:
            name = extract_name_from_email_or_url(email, linkedin_url)

        if not category or category.lower() in {"contact not stated", "unknown", "n/a"}:
            local_part = email.split("@", 1)[0].split("+", 1)[0]
            generic_prefixes = {
                "hr", "careers", "career", "jobs", "hiring", "recruiting", "recruitment",
                "talent", "support", "contact", "info", "founders", "founder", "team",
                "internship", "internships", "connect", "admin", "official", "hello", "apply",
            }
            category = "Generic Hiring Inbox" if local_part in generic_prefixes else "Direct Contact"

        if email in sent_emails:
            stats["already_sent_skipped"] += 1
            stats["skipped_details"].append(f"Already sent: {email} ({company})")
            continue

        if is_blocked_contact(email, do_not_contact):
            stats["do_not_contact_skipped"] += 1
            stats["skipped_details"].append(f"Do-not-contact: {email} ({company})")
            continue

        if email in seen_emails:
            stats["duplicates_removed"] += 1
            stats["skipped_details"].append(f"Duplicate: {email} ({company})")
            continue

        seen_emails.add(email)

        if not company_url and "@" in email:
            domain = email.split("@", 1)[1]
            if domain not in {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com"}:
                company_url = f"https://{domain}"

        if not notes and category:
            notes = f"Category: {category}" + (f" | Target Role: {role}" if role else "")

        campaign_row = {col: "" for col in ACTIVE_CAMPAIGN_COLUMNS}
        campaign_row.update({
            "name": name,
            "email": email,
            "company": company,
            "role": role,
            "category": category,
            "company_url": company_url,
            "linkedin_url": linkedin_url,
            "job_url": job_url,
            "notes": notes,
            "status": "PENDING",
            "followup_status": "PENDING",
        })
        clean_rows.append(campaign_row)

    save_active_campaign(clean_rows, active_path)
    stats["final_ready_count"] = len(clean_rows)
    logger.info(
        f"Ingested {input_path} -> {active_path}: "
        f"{stats['total_rows_read']} read, {stats['final_ready_count']} ready."
    )
    return stats


def print_ingestion_summary(stats: Dict[str, Any]) -> None:
    """Print human-readable summary of lead cleaning and ingestion."""
    print("\n" + "=" * 62)
    print("  LEAD INGESTION & CLEANING SUMMARY")
    print("=" * 62)
    print(f"Input file:             {stats['input_path']}")
    print(f"Output queue:           {stats['output_path']}")
    print("-" * 62)
    print(f"Total rows read:        {stats['total_rows_read']}")
    print(f"Duplicates removed:     {stats['duplicates_removed']}")
    print(f"Already-sent skipped:   {stats['already_sent_skipped']}")
    print(f"Do-not-contact skipped: {stats['do_not_contact_skipped']}")
    print(f"Invalid emails skipped: {stats['invalid_emails_skipped']}")
    print("-" * 62)
    print(f"Final ready count:      {stats['final_ready_count']}")
    print("=" * 62)
    if stats["skipped_details"]:
        print("\nSkipped records:")
        for msg in stats["skipped_details"]:
            print(f"  - {msg}")
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean and ingest CSV/XLSX leads into data/active_campaign.csv")
    parser.add_argument("input_file", help="Path to CSV or XLSX leads file")
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    parser.add_argument("--append", action="store_true", help="Append to existing data/active_campaign.csv instead of replacing")
    args = parser.parse_args()

    summary = ingest_leads_to_active_campaign(
        input_path=args.input_file,
        sheet_name=args.sheet,
        append=args.append,
    )
    print_ingestion_summary(summary)
