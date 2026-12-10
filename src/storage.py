"""Storage and persistence utilities for drafts, send history, active campaign, and blacklist."""
import os
import csv
import json
import pandas as pd
from typing import List, Dict, Set, Optional, Any
from src.models import EmailDraft
from src.logger import get_logger

logger = get_logger()

ACTIVE_CAMPAIGN_COLUMNS = [
    "name",
    "email",
    "company",
    "role",
    "category",
    "company_url",
    "linkedin_url",
    "job_url",
    "notes",
    "selected_resume",
    "resume_reason",
    "subject",
    "body",
    "followup_subject",
    "followup_body",
    "sender_email",
    "status",
    "sent_at",
    "message_id",
    "followup_due_date",
    "followup_status",
    "followup_sent_at",
    "followup_message_id",
    "replied",
    "bounced",
    "unsubscribed",
]


def load_do_not_contact(file_path: str) -> Set[str]:
    """Load set of blacklisted emails or domains from do_not_contact.txt."""
    if not os.path.exists(file_path):
        return set()

    entries = set()
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    entries.add(line.lower())
    except Exception as e:
        logger.error(f"Error reading do_not_contact list {file_path}: {e}")
    return entries


def is_blocked_contact(email: str, do_not_contact: Set[str]) -> bool:
    """Return True if email or its domain matches an entry in do_not_contact."""
    if not email or not do_not_contact:
        return False
    clean = email.strip().lower()
    if clean in do_not_contact:
        return True
    if "@" in clean:
        domain = clean.split("@", 1)[1]
        if domain in do_not_contact or f"@{domain}" in do_not_contact:
            return True
    return False


def add_to_do_not_contact(file_path: str, email: str) -> None:
    """Add a single email to the blacklist file."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    clean_email = email.strip().lower()
    with open(file_path, "a", encoding="utf-8") as f:
        f.write(f"{clean_email}\n")
    logger.info(f"Added '{clean_email}' to do-not-contact blacklist.")


def load_send_history(file_path: str) -> Dict[str, Dict[str, Any]]:
    """Load send history mapping from send_history.json."""
    if not os.path.exists(file_path):
        return {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {k.strip().lower(): v for k, v in data.items()}
    except Exception as e:
        logger.error(f"Error loading send history {file_path}: {e}")
        return {}


def save_send_history(file_path: str, history: Dict[str, Dict[str, Any]]) -> None:
    """Persist send history dictionary to send_history.json."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    try:
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2)
    except Exception as e:
        logger.error(f"Failed to save send history {file_path}: {e}")


def record_send_event(file_path: str, email: str, record: Dict[str, Any]) -> None:
    """Record an initial sent email entry into send_history.json."""
    history = load_send_history(file_path)
    key = email.strip().lower()
    existing = history.get(key, {})
    merged = {**existing, **record}
    history[key] = merged
    save_send_history(file_path, history)


def record_followup_event(file_path: str, email: str, record: Dict[str, Any]) -> None:
    """Record a sent follow-up email entry into send_history.json preserving initial metadata."""
    history = load_send_history(file_path)
    key = email.strip().lower()
    existing = history.get(key, {"status": "SENT"})
    existing.update(record)
    history[key] = existing
    save_send_history(file_path, history)


def get_daily_send_counts(
    history: Dict[str, Dict[str, Any]],
    date_str: str,
    default_sender: str = "jkritik8@gmail.com",
) -> Dict[str, Dict[str, int]]:
    """Count initial and follow-up emails sent per sender_email on date_str (YYYY-MM-DD)."""
    counts: Dict[str, Dict[str, int]] = {}

    def _inc(sender: str, kind: str) -> None:
        s = (sender or default_sender).strip().lower()
        if s not in counts:
            counts[s] = {"initial": 0, "followup": 0}
        counts[s][kind] += 1

    for rec in history.values():
        if not isinstance(rec, dict):
            continue
        sent_at = str(rec.get("sent_at") or "")
        if sent_at.startswith(date_str):
            _inc(rec.get("sender_email") or default_sender, "initial")
        fu_sent_at = str(rec.get("followup_1_sent_at") or "")
        if fu_sent_at.startswith(date_str):
            fu_sender = rec.get("followup_1_sender_email") or rec.get("sender_email") or default_sender
            _inc(fu_sender, "followup")

    return counts


def load_active_campaign(file_path: str) -> List[Dict[str, str]]:
    """Load rows from data/active_campaign.csv with normalized columns."""
    if not os.path.exists(file_path):
        return []
    rows: List[Dict[str, str]] = []
    try:
        with open(file_path, "r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                normalized = {col: (row.get(col) or "").strip() for col in ACTIVE_CAMPAIGN_COLUMNS}
                for k, v in row.items():
                    if k and k not in normalized:
                        normalized[k] = (v or "").strip()
                rows.append(normalized)
    except Exception as e:
        logger.error(f"Error loading active campaign {file_path}: {e}")
    return rows


def save_active_campaign(rows: List[Dict[str, Any]], file_path: str) -> None:
    """Save rows to data/active_campaign.csv preserving standard column order."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    extra_cols: List[str] = []
    for r in rows:
        for k in r.keys():
            if k not in ACTIVE_CAMPAIGN_COLUMNS and k not in extra_cols:
                extra_cols.append(k)
    fieldnames = ACTIVE_CAMPAIGN_COLUMNS + extra_cols
    try:
        with open(file_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: ("" if r.get(k) is None else str(r.get(k))) for k in fieldnames})
    except Exception as e:
        logger.error(f"Error saving active campaign {file_path}: {e}")


def save_drafts(drafts: List[EmailDraft], csv_path: str, json_path: str) -> None:
    """Save email drafts to both CSV and JSON formats."""
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)
    os.makedirs(os.path.dirname(json_path), exist_ok=True)

    # 1. Save JSON
    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump([d.model_dump() for d in drafts], f, indent=2)
    except Exception as e:
        logger.error(f"Failed to save drafts to JSON {json_path}: {e}")

    # 2. Save CSV
    try:
        rows = []
        for d in drafts:
            rows.append({
                "email": d.email,
                "name": d.name,
                "company": d.company,
                "role": d.role,
                "subject": d.subject,
                "body": d.body,
                "selected_resume": d.selected_resume,
                "resume_reason": d.resume_reason,
                "confidence": d.confidence,
                "quality_score": d.quality_score,
                "status": d.status,
                "sender_email": d.sender_email or "",
                "message_id": d.message_id or "",
                "sent_at": d.sent_at or "",
                "error_message": d.error_message or ""
            })
        df = pd.DataFrame(rows)
        df.to_csv(csv_path, index=False, encoding="utf-8")
        logger.info(f"Saved {len(drafts)} drafts to {csv_path} and {json_path}")
    except Exception as e:
        logger.error(f"Failed to save drafts to CSV {csv_path}: {e}")


def load_drafts(json_path: str, csv_path: Optional[str] = None) -> List[EmailDraft]:
    """Load generated email drafts from storage."""
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return [EmailDraft(**item) for item in data]
        except Exception as e:
            logger.error(f"Failed to load drafts from JSON: {e}")

    if csv_path and os.path.exists(csv_path):
        try:
            df = pd.read_csv(csv_path, dtype=str)
            drafts = []
            for _, row in df.iterrows():
                drafts.append(EmailDraft(
                    email=str(row.get("email", "")),
                    name=str(row.get("name", "")),
                    company=str(row.get("company", "")),
                    role=str(row.get("role", "")),
                    subject=str(row.get("subject", "")),
                    body=str(row.get("body", "")),
                    selected_resume=str(row.get("selected_resume", "Kritik_Jain_CV.pdf")),
                    resume_reason=str(row.get("resume_reason", "")),
                    confidence=float(row.get("confidence", 0.90)),
                    quality_score=float(row.get("quality_score", 1.0)),
                    status=str(row.get("status", "GENERATED")),
                    sender_email=str(row.get("sender_email", "")) or None,
                    message_id=str(row.get("message_id", "")) or None,
                    sent_at=str(row.get("sent_at", "")) or None,
                    error_message=str(row.get("error_message", "")) or None
                ))
            return drafts
        except Exception as e:
            logger.error(f"Failed to load drafts from CSV: {e}")

    return []


def _append_row_to_csv(file_path: str, row: Dict[str, Any], fieldnames: List[str]) -> None:
    """Helper to append a clean row to CSV, creating headers if the file is new."""
    file_exists = os.path.exists(file_path) and os.path.getsize(file_path) > 0
    with open(file_path, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def _remove_row_from_csv(file_path: str, email_lower: str) -> None:
    """Helper to remove a sent email row from pending CSV sheets."""
    if not os.path.exists(file_path):
        return
    rows = []
    fieldnames = []
    with open(file_path, mode="r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        for r in reader:
            target_email = r.get("Email") or r.get("Email address") or ""
            if target_email.strip().lower() != email_lower:
                rows.append(r)
    with open(file_path, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def sync_trackers_on_send(
    data_dir: str,
    draft: EmailDraft,
    now_str: str,
    campaign_name: Optional[str] = None
) -> None:
    """Legacy helper retained for compatibility with external trackers/tests."""
    try:
        clean_date = now_str.replace("T", " ")[:19]
        email_lower = draft.email.strip().lower()

        if not campaign_name:
            c_low = draft.company.lower()
            e_low = draft.email.lower()
            if any(x in c_low or x in e_low for x in [".co.uk", "uk", "adecco", "brook street", "castlefield", "barker ross", "acorn"]):
                campaign_name = "UK Tech & Recruiting"
            elif any(x in c_low or x in e_low for x in [".dev", ".io", ".us", "typify", "pond ai", "sidekick", "estuary", "krea"]):
                campaign_name = "US Tech & AI"
            else:
                campaign_name = "India Founders & Tech"

        if "uk" in campaign_name.lower():
            target_sent_file = os.path.join(data_dir, "sent_uk_campaign.csv")
        elif "us" in campaign_name.lower():
            target_sent_file = os.path.join(data_dir, "sent_us_campaign.csv")
        else:
            target_sent_file = os.path.join(data_dir, "sent_india_outreach.csv")

        sent_row = {
            "Name": draft.name,
            "Company": draft.company,
            "Email": draft.email,
            "Role": draft.role,
            "Subject": draft.subject,
            "Resume": draft.selected_resume,
            "Campaign": campaign_name,
            "Status": "SENT",
            "Date Sent": clean_date
        }
        sent_fields = ["Name", "Company", "Email", "Role", "Subject", "Resume", "Campaign", "Status", "Date Sent"]

        _append_row_to_csv(target_sent_file, sent_row, sent_fields)
        master_sent_file = os.path.join(data_dir, "sent_all_outreach.csv")
        _append_row_to_csv(master_sent_file, sent_row, sent_fields)

        for pending_fname in ["pending_india_founders.csv", "pending_all_outreach.csv"]:
            pending_path = os.path.join(data_dir, pending_fname)
            _remove_row_from_csv(pending_path, email_lower)

        tracker_path = os.path.join(data_dir, "founder_outreach_tracker.csv")
        if os.path.exists(tracker_path):
            try:
                df = pd.read_csv(tracker_path, dtype=str)
                mask = df["Email address"].str.lower() == email_lower
                if mask.any():
                    df.loc[mask, "Status (Drafted / Approved / Sent / Replied / Follow-up needed)"] = "Sent"
                    df.loc[mask, "Date sent"] = clean_date
                    df.to_csv(tracker_path, index=False, encoding="utf-8")
            except Exception as ex:
                logger.error(f"Error updating tracker CSV: {ex}")

        logger.info(f"Synchronized CSV trackers for {draft.email} (Status: SENT)")
    except Exception as e:
        logger.error(f"Failed to sync trackers for {draft.email}: {e}")
