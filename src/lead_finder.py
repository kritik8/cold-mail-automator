"""Lightweight LiteLLM-powered Lead Finder for SDE Intern, FDE Intern, and GTM roles.

Fetches recent startups from public sources (YC public directory + TechCrunch/Crunchbase funding RSS),
extracts structured lead metadata via LiteLLM, generates candidate founder email patterns,
verifies domain MX records with dnspython, deduplicates against existing history/campaigns,
and appends leads to data/raw_leads/discovered_leads_YYYY_MM_DD.csv.
"""
import os
import re
import csv
import json
import argparse
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple, Set

import requests
from bs4 import BeautifulSoup

try:
    import dns.resolver
    HAS_DNSPYTHON = True
except ImportError:
    HAS_DNSPYTHON = False

from src.config import load_config, AppConfig
from src.llm import call_llm
from src.csv_loader import is_valid_email
from src.storage import (
    load_send_history,
    load_do_not_contact,
    is_blocked_contact,
    load_active_campaign,
)
from src.logger import get_logger

logger = get_logger()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

YC_HIRING_API = "https://yc-oss.github.io/api/companies/hiring.json"
YC_BATCH_API_TMPL = "https://yc-oss.github.io/api/batches/{batch}.json"
TECHCRUNCH_STARTUPS_RSS = "https://techcrunch.com/category/startups/feed/"
CRUNCHBASE_NEWS_RSS = "https://news.crunchbase.com/feed/"

DEFAULT_YC_BATCHES = ("W24", "S24", "W25", "S25", "W26")
TARGET_ROLES = ("SDE Intern", "FDE Intern", "GTM")

DISCOVERED_COLUMNS = [
    "name",
    "email",
    "candidate_emails",
    "company",
    "role",
    "role_fit",
    "company_url",
    "website_domain",
    "remote_or_location",
    "personalization_hook",
    "verification_status",
    "source",
    "notes",
    "discovered_at",
]


def extract_domain(url_or_domain: str) -> str:
    """Normalize a URL or domain string to a bare lowercase domain."""
    raw = (url_or_domain or "").strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = parsed.netloc or parsed.path.split("/")[0]
    host = host.split(":")[0].strip()
    if host.startswith("www."):
        host = host[4:]
    if "." not in host or " " in host:
        return ""
    return host


def generate_email_patterns(person_name: str, domain: str, public_email: str = "") -> List[str]:
    """Generate prioritized candidate email addresses for a founder/hiring manager."""
    domain = extract_domain(domain)
    if not domain:
        return []

    candidates: List[str] = []
    if public_email and is_valid_email(public_email):
        candidates.append(public_email.strip().lower())

    clean_name = re.sub(r"[^a-zA-Z\s\-]", "", person_name or "").strip().lower()
    parts = [p for p in re.split(r"[\s\-]+", clean_name) if p]

    if parts and parts[0] not in {"unknown", "team", "founder", "hiring", "careers"}:
        first = parts[0]
        candidates.append(f"{first}@{domain}")
        if len(parts) >= 2:
            last = parts[-1]
            candidates.append(f"{first}.{last}@{domain}")
            candidates.append(f"{first[0]}{last}@{domain}")
    else:
        candidates.extend([
            f"founders@{domain}",
            f"careers@{domain}",
            f"hiring@{domain}",
        ])

    # Preserve order while deduplicating
    seen: Set[str] = set()
    unique: List[str] = []
    for em in candidates:
        if em not in seen and is_valid_email(em):
            seen.add(em)
            unique.append(em)
    return unique


def verify_domain_mx(domain: str, cache: Optional[Dict[str, Tuple[bool, str]]] = None) -> Tuple[bool, str]:
    """Check if domain has DNS MX records via dnspython. Returns (has_mx, verification_status)."""
    clean_domain = extract_domain(domain)
    if not clean_domain:
        return False, "needs_manual_check"

    if cache is not None and clean_domain in cache:
        return cache[clean_domain]

    has_mx = False
    if HAS_DNSPYTHON:
        try:
            answers = dns.resolver.resolve(clean_domain, "MX", lifetime=3.0)
            has_mx = len(answers) > 0
        except Exception:
            has_mx = False
    else:
        logger.warning("dnspython is not installed; skipping live MX check.")

    status = "verified_mx" if has_mx else "needs_manual_check"
    if cache is not None:
        cache[clean_domain] = (has_mx, status)
    return has_mx, status


def fetch_yc_companies(
    batches: Tuple[str, ...] = DEFAULT_YC_BATCHES,
    limit: int = 20,
    timeout: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch hiring/AI/B2B companies from Y Combinator public JSON directory."""
    batch_set = {b.strip().upper() for b in batches}
    raw_items: List[Dict[str, Any]] = []

    try:
        resp = requests.get(YC_HIRING_API, headers=HEADERS, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                raw_items = data
    except Exception as e:
        logger.warning(f"YC hiring directory fetch failed ({e}); trying batch endpoints.")

    if not raw_items:
        for batch in batches:
            try:
                url = YC_BATCH_API_TMPL.format(batch=batch.lower())
                resp = requests.get(url, headers=HEADERS, timeout=timeout)
                if resp.status_code == 200 and isinstance(resp.json(), list):
                    raw_items.extend(resp.json())
            except Exception:
                continue

    filtered: List[Dict[str, Any]] = []
    for item in raw_items:
        batch = str(item.get("batch") or "").strip().upper()
        if batch_set and batch not in batch_set:
            continue
        tags = [str(t).lower() for t in (item.get("tags") or [])]
        industries = [str(i).lower() for i in (item.get("industries") or [])]
        combined_tags = " ".join(tags + industries)
        one_liner = str(item.get("one_liner") or "")
        long_desc = str(item.get("long_description") or "")
        is_hiring = bool(item.get("isHiring", True))

        if not is_hiring:
            continue
        if not any(k in (combined_tags + " " + one_liner).lower() for k in ["ai", "b2b", "saas", "developer", "api", "software", "agent", "data", "cloud"]):
            continue

        website = str(item.get("website") or "")
        domain = extract_domain(website)
        if not domain:
            continue

        regions = ", ".join(item.get("regions") or [])
        all_locs = str(item.get("all_locations") or regions or "Remote / US")
        snippet = (
            f"Company: {item.get('name', '')}\n"
            f"Batch: {batch}\n"
            f"Website: {website}\n"
            f"Locations: {all_locs}\n"
            f"Tags: {', '.join((item.get('tags') or [])[:6])}\n"
            f"One-liner: {one_liner}\n"
            f"Description: {long_desc[:500]}"
        )
        filtered.append({
            "source": f"YC ({batch})",
            "company_hint": str(item.get("name") or ""),
            "domain_hint": domain,
            "location_hint": all_locs,
            "snippet": snippet,
            "url": website or item.get("url", ""),
        })
        if len(filtered) >= limit:
            break

    logger.info(f"Fetched {len(filtered)} matching YC companies from batches {sorted(batch_set)}.")
    return filtered


def fetch_funding_rss(limit: int = 15, timeout: int = 12) -> List[Dict[str, Any]]:
    """Fetch recent startup/funding items from TechCrunch Startups & Crunchbase News RSS feeds."""
    feeds = [
        ("TechCrunch Startups RSS", TECHCRUNCH_STARTUPS_RSS),
        ("Crunchbase News RSS", CRUNCHBASE_NEWS_RSS),
    ]
    keywords = ("seed", "series a", "raises", "raised", "funding", "ai", "startup", "founded", "launch")
    items_out: List[Dict[str, Any]] = []

    for feed_name, url in feeds:
        if len(items_out) >= limit:
            break
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code != 200:
                logger.warning(f"RSS feed {feed_name} returned HTTP {resp.status_code}")
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                raw_desc = (item.findtext("description") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()

                desc_text = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
                combined = f"{title} {desc_text}".lower()
                if not any(k in combined for k in keywords):
                    continue

                snippet = (
                    f"Headline: {title}\n"
                    f"Published: {pub_date}\n"
                    f"Article URL: {link}\n"
                    f"Summary: {desc_text[:700]}"
                )
                items_out.append({
                    "source": feed_name,
                    "company_hint": "",
                    "domain_hint": "",
                    "location_hint": "",
                    "snippet": snippet,
                    "url": link,
                })
                if len(items_out) >= limit:
                    break
        except Exception as e:
            logger.warning(f"Error fetching {feed_name}: {e}")

    logger.info(f"Fetched {len(items_out)} startup funding articles from RSS feeds.")
    return items_out


def _fallback_extract_from_item(raw_item: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic fallback extraction if LiteLLM is unavailable or running offline."""
    snippet = raw_item.get("snippet", "")
    company = raw_item.get("company_hint", "")
    if not company:
        m = re.search(r"Headline:\s*([A-Z][A-Za-z0-9\.\-]+(?:\s+[A-Z][A-Za-z0-9\.\-]+)?)", snippet)
        company = m.group(1) if m else "Unknown Startup"

    domain = raw_item.get("domain_hint", "")
    text_low = snippet.lower()
    if any(k in text_low for k in ["gtm", "sales", "marketing", "growth", "revenue"]):
        role_fit = "GTM"
    elif any(k in text_low for k in ["forward deployed", "fde", "customer", "integration", "agent", "llm"]):
        role_fit = "FDE Intern"
    else:
        role_fit = "SDE Intern"

    hook_line = ""
    for line in snippet.splitlines():
        if line.startswith("One-liner:") or line.startswith("Headline:"):
            hook_line = line.split(":", 1)[1].strip()
            break

    return {
        "company_name": company,
        "website_domain": domain,
        "founder_or_hiring_manager_name": "",
        "public_email": "",
        "role_fit": role_fit,
        "remote_or_location": raw_item.get("location_hint") or "Remote / Global",
        "personalization_hook": hook_line[:160] if hook_line else f"Recent growth and product momentum at {company}.",
    }


def extract_lead_with_llm(
    raw_item: Dict[str, Any],
    config: AppConfig,
    force_mock: bool = False,
) -> Optional[Dict[str, Any]]:
    """Use LiteLLM (via src/llm.py) to extract structured startup & hiring lead fields."""
    fallback = _fallback_extract_from_item(raw_item)
    snippet = raw_item.get("snippet", "")

    prompt = f"""
Extract structured cold-outreach lead information from this startup snippet for a candidate targeting SDE Intern, FDE Intern, or GTM roles (including remote/global startups).

STARTUP SNIPPET:
{snippet}

Return strictly valid JSON with these exact keys:
{{
  "company_name": "Startup name",
  "website_domain": "bare domain like acme.ai (empty string if unknown)",
  "founder_or_hiring_manager_name": "Founder, CTO, CEO, or hiring manager full name if mentioned, else empty string",
  "public_email": "Email address if explicitly shown in snippet, else empty string",
  "role_fit": "One of: SDE Intern, FDE Intern, or GTM",
  "remote_or_location": "Remote / Global / City, Country",
  "personalization_hook": "1 crisp, specific sentence referencing their product, batch, or funding news for a cold email opener"
}}
"""
    if force_mock:
        return fallback

    try:
        res = call_llm(
            prompt=prompt.strip(),
            system_prompt="You are a startup research analyst extracting structured B2B/engineering hiring leads. Output valid JSON only.",
            model=config.llm_model,
            api_key=config.litellm_api_key,
            api_base=config.litellm_proxy_url,
            temperature=0.1,
            fallback_response=fallback,
        )
        if not isinstance(res, dict) or not res.get("company_name"):
            return fallback
        return res
    except Exception as e:
        logger.warning(f"LLM lead extraction failed ({e}); using fallback parser.")
        return fallback


def _load_existing_discovered_keys(csv_path: str) -> Tuple[Set[str], Set[str]]:
    """Return existing (emails, company_domains) already present in discovered_leads CSV."""
    emails: Set[str] = set()
    domains: Set[str] = set()
    if not os.path.exists(csv_path):
        return emails, domains
    try:
        with open(csv_path, "r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                em = (row.get("email") or "").strip().lower()
                dom = extract_domain(row.get("website_domain") or row.get("company_url") or "")
                if em:
                    emails.add(em)
                if dom:
                    domains.add(dom)
    except Exception as e:
        logger.warning(f"Could not inspect existing discovered leads {csv_path}: {e}")
    return emails, domains


def discover_leads(
    source: str = "all",
    batches: Tuple[str, ...] = DEFAULT_YC_BATCHES,
    limit: int = 15,
    roles: Tuple[str, ...] = TARGET_ROLES,
    verify_mx: bool = True,
    force_mock: bool = False,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run the end-to-end LiteLLM lead discovery pipeline and append deduplicated leads to CSV."""
    config = load_config()
    today_str = datetime.now().strftime("%Y_%m_%d")
    out_csv = output_path or os.path.join(config.raw_leads_dir, f"discovered_leads_{today_str}.csv")
    os.makedirs(os.path.dirname(out_csv), exist_ok=True)

    # Gather raw startup items
    raw_items: List[Dict[str, Any]] = []
    src_low = source.strip().lower()
    if src_low in {"all", "yc"}:
        raw_items.extend(fetch_yc_companies(batches=batches, limit=limit))
    if src_low in {"all", "rss", "funding"}:
        raw_items.extend(fetch_funding_rss(limit=limit))

    # Deduplication sets
    history = load_send_history(config.send_history_path)
    sent_emails = set(history.keys())
    do_not_contact = load_do_not_contact(config.do_not_contact_path)
    active_rows = load_active_campaign(config.active_campaign_path)
    active_emails = {(r.get("email") or "").strip().lower() for r in active_rows if r.get("email")}
    discovered_emails, discovered_domains = _load_existing_discovered_keys(out_csv)

    mx_cache: Dict[str, Tuple[bool, str]] = {}
    allowed_roles = {r.strip().lower() for r in roles}
    discovered_rows: List[Dict[str, str]] = []
    stats = {
        "source": source,
        "raw_fetched": len(raw_items),
        "extracted": 0,
        "skipped_duplicate_or_blocked": 0,
        "skipped_no_domain": 0,
        "verified_mx": 0,
        "needs_manual_check": 0,
        "appended_count": 0,
        "output_csv": out_csv,
    }

    for item in raw_items:
        if len(discovered_rows) >= limit:
            break

        extracted = extract_lead_with_llm(item, config=config, force_mock=force_mock)
        if not extracted:
            continue
        stats["extracted"] += 1

        company = str(extracted.get("company_name") or "").strip()
        domain = extract_domain(str(extracted.get("website_domain") or item.get("domain_hint") or ""))
        if not company or not domain:
            stats["skipped_no_domain"] += 1
            continue

        if domain in discovered_domains:
            stats["skipped_duplicate_or_blocked"] += 1
            continue

        founder_name = str(extracted.get("founder_or_hiring_manager_name") or "").strip()
        public_email = str(extracted.get("public_email") or "").strip().lower()
        role_fit = str(extracted.get("role_fit") or "SDE Intern").strip()
        if allowed_roles and not any(ar in role_fit.lower() or role_fit.lower() in ar for ar in allowed_roles):
            # Normalize to SDE Intern if ambiguous
            role_fit = "SDE Intern"

        remote_loc = str(extracted.get("remote_or_location") or "Remote / Global").strip()
        hook = str(extracted.get("personalization_hook") or "").strip()

        candidates = generate_email_patterns(founder_name, domain, public_email=public_email)
        if not candidates:
            stats["skipped_no_domain"] += 1
            continue

        primary_email = candidates[0]
        if (
            primary_email in sent_emails
            or primary_email in active_emails
            or primary_email in discovered_emails
            or is_blocked_contact(primary_email, do_not_contact)
        ):
            stats["skipped_duplicate_or_blocked"] += 1
            continue

        if verify_mx:
            has_mx, ver_status = verify_domain_mx(domain, cache=mx_cache)
        else:
            has_mx, ver_status = False, "needs_manual_check"

        if ver_status == "verified_mx":
            stats["verified_mx"] += 1
        else:
            stats["needs_manual_check"] += 1

        discovered_emails.add(primary_email)
        discovered_domains.add(domain)

        display_name = founder_name or f"{company} Team"
        notes = f"{hook} | Location: {remote_loc} | Verification: {ver_status}".strip(" |")

        discovered_rows.append({
            "name": display_name,
            "email": primary_email,
            "candidate_emails": "; ".join(candidates),
            "company": company,
            "role": role_fit,
            "role_fit": role_fit,
            "company_url": f"https://{domain}",
            "website_domain": domain,
            "remote_or_location": remote_loc,
            "personalization_hook": hook,
            "verification_status": ver_status,
            "source": item.get("source", source),
            "notes": notes,
            "discovered_at": datetime.now().isoformat(timespec="seconds"),
        })

    # Append newly discovered leads to CSV
    if discovered_rows:
        file_exists = os.path.exists(out_csv) and os.path.getsize(out_csv) > 0
        with open(out_csv, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=DISCOVERED_COLUMNS)
            if not file_exists:
                writer.writeheader()
            writer.writerows(discovered_rows)
        stats["appended_count"] = len(discovered_rows)

    logger.info(
        f"Lead Finder complete: {stats['appended_count']} new leads appended to {out_csv} "
        f"(verified_mx={stats['verified_mx']}, needs_manual_check={stats['needs_manual_check']})."
    )
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Discover startup leads (SDE/FDE/GTM) via YC & funding RSS + LiteLLM + MX check.")
    parser.add_argument("--source", choices=["all", "yc", "rss"], default="all", help="Lead source to query")
    parser.add_argument("--batches", default="W24,S24,W25,S25,W26", help="Comma-separated YC batches to filter")
    parser.add_argument("--limit", type=int, default=15, help="Maximum new leads to discover and append")
    parser.add_argument("--roles", default="SDE Intern,FDE Intern,GTM", help="Comma-separated target roles")
    parser.add_argument("--no-mx", action="store_true", help="Skip DNS MX record verification")
    parser.add_argument("--mock", action="store_true", help="Use deterministic parser without calling LiteLLM API")
    parser.add_argument("--output", default=None, help="Optional custom output CSV path")
    args = parser.parse_args()

    batch_tuple = tuple(b.strip() for b in args.batches.split(",") if b.strip())
    role_tuple = tuple(r.strip() for r in args.roles.split(",") if r.strip())

    result = discover_leads(
        source=args.source,
        batches=batch_tuple,
        limit=args.limit,
        roles=role_tuple,
        verify_mx=not args.no_mx,
        force_mock=args.mock,
        output_path=args.output,
    )

    print("\n" + "=" * 62)
    print("  LITELLM LEAD FINDER SUMMARY")
    print("=" * 62)
    print(f"Source:                 {result['source']}")
    print(f"Raw startups fetched:   {result['raw_fetched']}")
    print(f"Structured extracted:   {result['extracted']}")
    print(f"Skipped (dup/blocked):  {result['skipped_duplicate_or_blocked']}")
    print(f"Skipped (no domain):    {result['skipped_no_domain']}")
    print(f"MX verified:            {result['verified_mx']}")
    print(f"Needs manual check:     {result['needs_manual_check']}")
    print(f"Appended to CSV:        {result['appended_count']} -> {result['output_csv']}")
    print("=" * 62 + "\n")
