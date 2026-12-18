"""Configuration loader for cold email outreach tool."""
import os
import json
from dataclasses import dataclass, field
from typing import Optional, List
from dotenv import load_dotenv
from src.models import SenderProfile, SMTPAccount
from src.logger import get_logger

# Load .env if present
load_dotenv()


@dataclass
class AppConfig:
    # LLM Settings
    litellm_api_key: Optional[str]
    litellm_proxy_url: Optional[str]
    llm_model: str

    # Primary SMTP Settings (backward-compatible)
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    smtp_use_tls: bool
    smtp_use_ssl: bool

    # Rate Limiting & Safety
    min_delay_seconds: int
    max_delay_seconds: int
    max_emails_per_run: int

    # Test Email
    test_email: str

    # Directories & Paths
    base_dir: str
    config_dir: str
    resumes_dir: str
    data_dir: str
    output_dir: str
    logs_dir: str
    profile_path: str
    do_not_contact_path: str
    send_history_path: str
    output_csv_path: str
    output_json_path: str

    # Sender Profile
    sender_profile: SenderProfile

    # Dual/Multi-Mailbox & Follow-up Settings
    smtp_accounts: List[SMTPAccount] = field(default_factory=list)
    daily_initial_limit_per_account: int = 15
    daily_followup_limit_per_account: int = 15
    followup_delay_days: int = 2
    active_campaign_path: str = ""
    raw_leads_dir: str = ""

    @property
    def active_smtp_accounts(self) -> List[SMTPAccount]:
        """Return only SMTP accounts that have both email and password configured."""
        return [acc for acc in self.smtp_accounts if acc.is_active]

    def get_smtp_account(self, email: str) -> Optional[SMTPAccount]:
        """Look up a configured SMTPAccount by email address (case-insensitive)."""
        target = (email or "").strip().lower()
        for acc in self.smtp_accounts:
            if acc.email.strip().lower() == target:
                return acc
        return None


def _parse_smtp_accounts(
    smtp_host: str,
    smtp_port: int,
    smtp_use_tls: bool,
    smtp_use_ssl: bool,
    default_email: str,
    daily_initial_limit: int,
    daily_followup_limit: int,
) -> List[SMTPAccount]:
    """Build list of configured SMTP accounts from environment variables."""
    accounts: List[SMTPAccount] = []
    seen_emails = set()

    def _add(email: str, password: str, init_lim: Optional[int] = None, fu_lim: Optional[int] = None) -> None:
        clean_email = (email or "").strip()
        if not clean_email or clean_email.lower() in seen_emails:
            return
        seen_emails.add(clean_email.lower())
        accounts.append(
            SMTPAccount(
                email=clean_email,
                password=(password or "").strip(),
                host=smtp_host,
                port=smtp_port,
                use_tls=smtp_use_tls,
                use_ssl=smtp_use_ssl,
                daily_initial_limit=init_lim if init_lim is not None else daily_initial_limit,
                daily_followup_limit=fu_lim if fu_lim is not None else daily_followup_limit,
            )
        )

    # 1. Optional JSON / delimited SMTP_ACCOUNTS override
    raw_accounts = os.getenv("SMTP_ACCOUNTS", "").strip()
    if raw_accounts:
        if raw_accounts.startswith("["):
            try:
                parsed = json.loads(raw_accounts)
                for item in parsed:
                    if isinstance(item, dict) and item.get("email"):
                        accounts.append(
                            SMTPAccount(
                                email=item["email"].strip(),
                                password=item.get("password", "").strip(),
                                host=item.get("host", smtp_host),
                                port=int(item.get("port", smtp_port)),
                                use_tls=bool(item.get("use_tls", smtp_use_tls)),
                                use_ssl=bool(item.get("use_ssl", smtp_use_ssl)),
                                daily_initial_limit=int(item.get("daily_initial_limit", daily_initial_limit)),
                                daily_followup_limit=int(item.get("daily_followup_limit", daily_followup_limit)),
                            )
                        )
                        seen_emails.add(item["email"].strip().lower())
            except Exception as e:
                get_logger().warning(f"Could not parse SMTP_ACCOUNTS JSON: {e}")
        else:
            for entry in raw_accounts.split(","):
                if ":" in entry:
                    em, pw = entry.split(":", 1)
                    _add(em, pw)

    # 2. Numbered SMTP_EMAIL_1 / SMTP_PASSWORD_1, SMTP_EMAIL_2 / SMTP_PASSWORD_2, ...
    legacy_user = os.getenv("SMTP_USERNAME", "").strip()
    legacy_pass = os.getenv("SMTP_PASSWORD", "").strip()

    for idx in range(1, 11):
        em = os.getenv(f"SMTP_EMAIL_{idx}", "").strip()
        pw = os.getenv(f"SMTP_PASSWORD_{idx}", "").strip()
        if idx == 1:
            em = em or legacy_user or default_email
            pw = pw or legacy_pass
        if em:
            raw_init = os.getenv(f"SMTP_INITIAL_LIMIT_{idx}", "").strip()
            raw_fu = os.getenv(f"SMTP_FOLLOWUP_LIMIT_{idx}", "").strip()
            init_lim = int(raw_init) if raw_init.isdigit() else None
            fu_lim = int(raw_fu) if raw_fu.isdigit() else None
            _add(em, pw, init_lim=init_lim, fu_lim=fu_lim)

    # 3. Ensure at least legacy single-account entry exists if nothing numbered matched
    if not accounts:
        _add(legacy_user or default_email, legacy_pass)

    return accounts


def load_config(base_dir: Optional[str] = None) -> AppConfig:
    """Load application configuration from environment variables and config files."""
    if base_dir is None:
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

    config_dir = os.path.join(base_dir, "config")
    resumes_dir = os.path.join(base_dir, "resumes")
    data_dir = os.path.join(base_dir, "data")
    raw_leads_dir = os.path.join(data_dir, "raw_leads")
    output_dir = os.path.join(base_dir, "output")
    logs_dir = os.path.join(base_dir, "logs")

    os.makedirs(config_dir, exist_ok=True)
    os.makedirs(resumes_dir, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(raw_leads_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(logs_dir, exist_ok=True)

    profile_path = os.path.join(config_dir, "profile.json")
    do_not_contact_path = os.path.join(data_dir, "do_not_contact.txt")
    send_history_path = os.path.join(data_dir, "send_history.json")
    active_campaign_path = os.path.join(data_dir, "active_campaign.csv")
    output_csv_path = os.path.join(output_dir, "generated_emails.csv")
    output_json_path = os.path.join(output_dir, "generated_emails.json")

    # Load sender profile
    if os.path.exists(profile_path):
        try:
            with open(profile_path, "r", encoding="utf-8") as f:
                profile_data = json.load(f)
                sender_profile = SenderProfile(**profile_data)
        except Exception as e:
            get_logger().warning(f"Could not parse profile.json: {e}. Using defaults.")
            sender_profile = SenderProfile()
    else:
        sender_profile = SenderProfile()

    # Rate limits with safe defaults (2-6 minutes jitter, 15 initial + 15 followups per account)
    min_delay = int(os.getenv("MIN_DELAY_SECONDS", "120"))
    max_delay = int(os.getenv("MAX_DELAY_SECONDS", "360"))
    if min_delay > max_delay:
        min_delay, max_delay = max_delay, min_delay

    daily_initial_limit = int(os.getenv("DAILY_INITIAL_LIMIT_PER_ACCOUNT", "15"))
    daily_followup_limit = int(os.getenv("DAILY_FOLLOWUP_LIMIT_PER_ACCOUNT", "15"))
    followup_delay_days = int(os.getenv("FOLLOWUP_DELAY_DAYS", "2"))
    max_emails = int(os.getenv("MAX_EMAILS_PER_RUN", "60"))

    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_use_tls = os.getenv("SMTP_USE_TLS", "true").lower() in ("true", "1", "yes")
    smtp_use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() in ("true", "1", "yes")

    smtp_accounts = _parse_smtp_accounts(
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_use_tls=smtp_use_tls,
        smtp_use_ssl=smtp_use_ssl,
        default_email=sender_profile.email,
        daily_initial_limit=daily_initial_limit,
        daily_followup_limit=daily_followup_limit,
    )

    primary_username = smtp_accounts[0].email if smtp_accounts else os.getenv("SMTP_USERNAME", sender_profile.email)
    primary_password = smtp_accounts[0].password if smtp_accounts else os.getenv("SMTP_PASSWORD", "")

    return AppConfig(
        litellm_api_key=os.getenv("LITELLM_API_KEY") or os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("ANTHROPIC_API_KEY"),
        litellm_proxy_url=os.getenv("LITELLM_PROXY_URL") or os.getenv("LITELLM_API_BASE") or os.getenv("API_BASE"),
        llm_model=os.getenv("LITELLM_MODEL") or os.getenv("LLM_MODEL", "google/gemini-3-flash-preview"),
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_username=primary_username,
        smtp_password=primary_password,
        smtp_use_tls=smtp_use_tls,
        smtp_use_ssl=smtp_use_ssl,
        min_delay_seconds=min_delay,
        max_delay_seconds=max_delay,
        max_emails_per_run=max_emails,
        test_email=os.getenv("TEST_EMAIL", sender_profile.email),
        base_dir=base_dir,
        config_dir=config_dir,
        resumes_dir=resumes_dir,
        data_dir=data_dir,
        output_dir=output_dir,
        logs_dir=logs_dir,
        profile_path=profile_path,
        do_not_contact_path=do_not_contact_path,
        send_history_path=send_history_path,
        output_csv_path=output_csv_path,
        output_json_path=output_json_path,
        sender_profile=sender_profile,
        smtp_accounts=smtp_accounts,
        daily_initial_limit_per_account=daily_initial_limit,
        daily_followup_limit_per_account=daily_followup_limit,
        followup_delay_days=followup_delay_days,
        active_campaign_path=active_campaign_path,
        raw_leads_dir=raw_leads_dir,
    )
