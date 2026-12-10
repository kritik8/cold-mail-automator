"""CSV and Excel lead loader with validation, normalization, preamble detection, and deduplication."""
import os
import re
import pandas as pd
from typing import List, Tuple, Set, Optional
from src.models import Lead
from src.storage import is_blocked_contact
from src.logger import get_logger

logger = get_logger()

EMAIL_REGEX = re.compile(r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$')

# Column mapping aliases for robustness
COLUMN_ALIASES = {
    "name": [
        "name", "full_name", "fullname", "contact_name", "first_name",
        "person_name", "lead_name", "candidate_name", "founder_name",
        "founder_or_hiring_manager_name", "recipient_name"
    ],
    "email": [
        "email", "email_address", "mail", "contact_email", "work_email",
        "e_mail", "recipient_email"
    ],
    "company": [
        "company", "company_name", "organization", "org", "firm",
        "startup", "employer"
    ],
    "role": [
        "role", "role_applied", "role_fit", "job_title", "title",
        "position", "designation", "contact_role", "target_role"
    ],
    "category": ["category", "type", "segment", "track"],
    "company_url": [
        "company_url", "website", "url", "company_website", "domain",
        "website_domain", "web_url"
    ],
    "linkedin_url": ["linkedin_url", "linkedin", "linkedin_profile", "person_linkedin"],
    "job_url": ["job_url", "career_url", "job_link", "posting_url", "job_posting"],
    "notes": [
        "notes", "note", "context", "description", "background",
        "comments", "info", "personalization_hook", "company_detail"
    ]
}


def normalize_column_name(col: str) -> str:
    """Normalize string column name to canonical schema key."""
    clean = re.sub(r'[^a-zA-Z0-9_]', '', col.strip().lower().replace(' ', '_').replace('-', '_'))
    for canonical, aliases in COLUMN_ALIASES.items():
        if clean in aliases:
            return canonical
    return clean


def is_valid_email(email: str) -> bool:
    """Check if the string matches a valid email pattern."""
    if not email or not isinstance(email, str):
        return False
    return bool(EMAIL_REGEX.match(email.strip()))


def _promote_preamble_header(df_raw: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Scan first 25 rows of a headerless sheet to locate a real header row."""
    max_scan = min(25, len(df_raw))
    for r_idx in range(max_scan):
        row_vals = [normalize_column_name(str(v)) if pd.notna(v) else "" for v in df_raw.iloc[r_idx].tolist()]
        if "email" in row_vals and ("company" in row_vals or "name" in row_vals):
            df_slice = df_raw.iloc[r_idx + 1:].copy()
            df_slice.columns = row_vals
            df_slice = df_slice.reset_index(drop=True)
            return df_slice
    return None


def read_tabular_leads(file_path: str, sheet_name: Optional[str] = None) -> pd.DataFrame:
    """Read CSV or Excel leads file, handling multi-row title preambles automatically."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext in [".xlsx", ".xls"]:
        xl = pd.ExcelFile(file_path)
        sheets_to_try = [sheet_name] if sheet_name else xl.sheet_names
        for s in sheets_to_try:
            df = pd.read_excel(file_path, sheet_name=s, dtype=str)
            df.columns = [normalize_column_name(str(c)) for c in df.columns]
            if all(col in df.columns for col in ["name", "email", "company"]):
                return df
            df_raw = pd.read_excel(file_path, sheet_name=s, header=None, dtype=str)
            promoted = _promote_preamble_header(df_raw)
            if promoted is not None and all(col in promoted.columns for col in ["name", "email", "company"]):
                return promoted
        # Fallback to first sheet
        df = pd.read_excel(file_path, sheet_name=sheets_to_try[0], dtype=str)
        df.columns = [normalize_column_name(str(c)) for c in df.columns]
        return df

    df = pd.read_csv(file_path, dtype=str)
    df.columns = [normalize_column_name(str(c)) for c in df.columns]
    if not all(col in df.columns for col in ["name", "email", "company"]):
        df_raw = pd.read_csv(file_path, header=None, dtype=str)
        promoted = _promote_preamble_header(df_raw)
        if promoted is not None:
            return promoted
    return df


def load_leads_file(
    file_path: str,
    do_not_contact_emails: Optional[Set[str]] = None,
    sent_emails: Optional[Set[str]] = None
) -> Tuple[List[Lead], List[str]]:
    """
    Load leads from CSV or XLSX file.
    Performs:
    - Normalization of column names (including preamble header detection)
    - Whitespace trimming
    - Required field validation (name, email, company)
    - Deduplication
    - Do-not-contact (email and domain) and already-sent filtering
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Input file not found at: {file_path}")

    do_not_contact = do_not_contact_emails or set()
    sent = {e.strip().lower() for e in (sent_emails or set())}
    ext = os.path.splitext(file_path)[1].lower()

    try:
        df = read_tabular_leads(file_path)
    except Exception as e:
        raise ValueError(f"Failed to read file {file_path}: {e}")

    mandatory = ["name", "email", "company"]
    missing_mandatory = [col for col in mandatory if col not in df.columns]
    if missing_mandatory:
        # Check if the file was headerless (e.g. legacy 2+ col files)
        try:
            if ext in [".xlsx", ".xls"]:
                df_raw = pd.read_excel(file_path, header=None, dtype=str)
            else:
                df_raw = pd.read_csv(file_path, header=None, dtype=str)

            if df_raw.shape[1] >= 2 and any(is_valid_email(str(val)) for val in df_raw.iloc[:, 1].dropna().head(5)):
                mapped_rows = []
                for _, r in df_raw.iterrows():
                    comp = str(r[0]).strip() if pd.notna(r[0]) else ""
                    em = str(r[1]).strip().lower() if pd.notna(r[1]) else ""
                    job_desc = str(r[2]).strip() if df_raw.shape[1] > 2 and pd.notna(r[2]) else ""
                    loc = str(r[3]).strip() if df_raw.shape[1] > 3 and pd.notna(r[3]) else ""

                    contact_raw = str(r[7]).strip() if df_raw.shape[1] > 7 and pd.notna(r[7]) else ""
                    name = contact_raw
                    role = "Engineering / Leadership"
                    for sep in [chr(183), "•", "-", "|"]:
                        if sep in contact_raw:
                            parts = contact_raw.split(sep)
                            name = parts[0].strip()
                            role = parts[1].strip()
                            break

                    notes = f"Roles: {job_desc}"
                    if loc:
                        notes += f" | Location: {loc}"

                    mapped_rows.append({
                        "name": name or comp,
                        "email": em,
                        "company": comp,
                        "role": role,
                        "category": "",
                        "company_url": "",
                        "linkedin_url": "",
                        "job_url": "",
                        "notes": notes
                    })
                df = pd.DataFrame(mapped_rows)
                missing_mandatory = []
        except Exception as e:
            logger.warning(f"Headerless auto-detection failed: {e}")

    if missing_mandatory:
        raise ValueError(f"Missing mandatory column(s) in {file_path}: {', '.join(missing_mandatory)}. Found columns: {list(df.columns)}")

    leads: List[Lead] = []
    skipped_messages: List[str] = []
    seen_in_batch: Set[str] = set()

    def _clean(val) -> str:
        s = "" if val is None or (isinstance(val, float) and pd.isna(val)) else str(val).strip()
        return "" if s.lower() == "nan" else s

    for idx, row in df.iterrows():
        row_num = idx + 2

        name = _clean(row.get("name", ""))
        email = _clean(row.get("email", "")).lower()
        company = _clean(row.get("company", ""))
        role = _clean(row.get("role", ""))
        category = _clean(row.get("category", ""))
        company_url = _clean(row.get("company_url", ""))
        linkedin_url = _clean(row.get("linkedin_url", ""))
        job_url = _clean(row.get("job_url", ""))
        notes = _clean(row.get("notes", ""))

        # Skip empty summary/total rows silently if everything key is empty
        if not name and not email:
            continue

        if not name or not email or not company:
            skipped_messages.append(f"Row {row_num}: Missing name, email, or company. Skipped.")
            continue

        if not is_valid_email(email):
            skipped_messages.append(f"Row {row_num}: Invalid email format '{email}'. Skipped.")
            continue

        if is_blocked_contact(email, do_not_contact):
            skipped_messages.append(f"Row {row_num}: '{email}' is in do-not-contact list. Skipped.")
            continue

        if email in sent:
            skipped_messages.append(f"Row {row_num}: '{email}' already received an email earlier. Skipped.")
            continue

        if email in seen_in_batch:
            skipped_messages.append(f"Row {row_num}: Duplicate email '{email}' in input file. Skipped.")
            continue

        seen_in_batch.add(email)

        leads.append(Lead(
            name=name,
            email=email,
            company=company,
            role=role,
            category=category,
            company_url=company_url,
            linkedin_url=linkedin_url,
            job_url=job_url,
            notes=notes,
            source_row=row_num
        ))

    logger.info(f"Loaded {len(leads)} valid leads from {file_path}. ({len(skipped_messages)} skipped)")
    return leads, skipped_messages
