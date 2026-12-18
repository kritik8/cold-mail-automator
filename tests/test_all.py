"""Comprehensive unit and integration tests for cold email outreach tool."""
import os
import json
import pytest
from src.models import Lead, EmailDraft, ResumeProfile, SenderProfile
from src.csv_loader import is_valid_email, normalize_column_name, load_leads_file
from src.resume_selector import score_resume_relevance, select_best_resume
from src.quality_checker import evaluate_email_quality
from src.storage import (
    load_do_not_contact,
    add_to_do_not_contact,
    load_send_history,
    record_send_event,
    save_drafts,
    load_drafts
)
from src.llm import clean_json_response, mock_generate_email
from src.smtp_sender import build_mime_message


def test_email_validation():
    assert is_valid_email("test@example.com") is True
    assert is_valid_email("first.last+tag@company.co.in") is True
    assert is_valid_email("invalid-email") is False
    assert is_valid_email("") is False
    assert is_valid_email("no_at_sign.com") is False


def test_column_normalization():
    assert normalize_column_name("Full Name") == "name"
    assert normalize_column_name("Work Email") == "email"
    assert normalize_column_name("Company Name") == "company"
    assert normalize_column_name("Job Title") == "role"
    assert normalize_column_name("Website") == "company_url"


def test_resume_relevance_scoring():
    ai_profile = ResumeProfile(
        filename="resume_1.pdf",
        file_path="resumes/resume_1.pdf",
        resume_name="AI Resume",
        target_profile="AI/ML Engineer, LLM Researcher",
        key_skills=["Python", "PyTorch", "LiteLLM", "RAG"],
        relevant_keywords=["ai", "llm", "rag", "pytorch"]
    )
    backend_profile = ResumeProfile(
        filename="resume_2.pdf",
        file_path="resumes/resume_2.pdf",
        resume_name="Backend Resume",
        target_profile="Backend Engineer, Systems Engineer",
        key_skills=["Go", "Redis", "Kafka", "PostgreSQL"],
        relevant_keywords=["backend", "go", "redis", "distributed"]
    )

    ai_lead_text = "XYZ AI building LLM agents and RAG pipelines"
    backend_lead_text = "ScaleInfra building distributed microservices in Go and Redis"

    assert score_resume_relevance(ai_lead_text, ai_profile) > score_resume_relevance(ai_lead_text, backend_profile)
    assert score_resume_relevance(backend_lead_text, backend_profile) > score_resume_relevance(backend_lead_text, ai_profile)


def test_clean_json_parsing():
    raw_markdown = '```json\n{"subject": "Hello", "confidence": 0.95}\n```'
    parsed = clean_json_response(raw_markdown)
    assert parsed["subject"] == "Hello"
    assert parsed["confidence"] == 0.95

    raw_with_text = 'Here is the response:\n{"selected_resume": "resume_1.pdf"}\nHope this helps!'
    parsed2 = clean_json_response(raw_with_text)
    assert parsed2["selected_resume"] == "resume_1.pdf"


def test_quality_checker_detects_cliches():
    lead = Lead(name="Rahul", email="rahul@xyz.ai", company="XYZ AI")
    
    # Bad email with cliché and fluff
    bad_draft = EmailDraft(
        email="rahul@xyz.ai",
        name="Rahul",
        company="XYZ AI",
        subject="Internship Application",
        body="I hope this email finds you well. I am writing to express my interest in your esteemed organization as a passionate individual.",
        selected_resume="resume_1.pdf",
        resume_reason="test"
    )
    result_bad = evaluate_email_quality(bad_draft, lead)
    assert result_bad.is_valid is False
    assert any("cliché" in issue for issue in result_bad.issues)

    # Good email following Tyagi guidelines
    good_draft = EmailDraft(
        email="rahul@xyz.ai",
        name="Rahul",
        company="XYZ AI",
        subject="AI agent workflows at XYZ AI — quick question",
        body=(
            "Hi Rahul,\n\n"
            "I've been following XYZ AI and really appreciate your focus on autonomous developer tooling. "
            "I'm an undergraduate at IIIT Bhopal specializing in LLM systems, where I recently built a RAG pipeline "
            "that cut latency by 35% with hybrid search. "
            "Would you be open to considering me for an AI engineering internship role?\n\n"
            "Best,\nKritik Jain"
        ),
        selected_resume="resume_1.pdf",
        resume_reason="test"
    )
    result_good = evaluate_email_quality(good_draft, lead)
    assert result_good.is_valid is True
    assert result_good.quality_score >= 0.85


def test_storage_and_blacklist(tmp_path):
    dnc_file = str(tmp_path / "do_not_contact.txt")
    add_to_do_not_contact(dnc_file, "blocked@company.com")
    
    blocked_set = load_do_not_contact(dnc_file)
    assert "blocked@company.com" in blocked_set

    # Test send history
    history_file = str(tmp_path / "send_history.json")
    record_send_event(history_file, "user@test.com", {"status": "SENT", "subject": "Test"})
    history = load_send_history(history_file)
    assert "user@test.com" in history
    assert history["user@test.com"]["status"] == "SENT"


def test_mime_message_attachment():
    msg, msg_id = build_mime_message(
        sender_name="Kritik Jain",
        sender_email="jkritik8@gmail.com",
        recipient_email="recipient@example.com",
        recipient_name="Recipient",
        subject="Subject line",
        body="Body text",
        attachment_path="resumes/Kritik_Jain_CV.pdf",
        in_reply_to="<orig-123@gmail.com>",
    )
    assert msg["From"] == "Kritik Jain <jkritik8@gmail.com>"
    assert msg["To"] == "Recipient <recipient@example.com>"
    assert msg["Subject"] == "Subject line"
    assert msg["Message-ID"] == msg_id
    assert msg["In-Reply-To"] == "<orig-123@gmail.com>"
    assert msg["References"] == "<orig-123@gmail.com>"


def test_sync_trackers_on_send(tmp_path):
    from src.storage import sync_trackers_on_send, _append_row_to_csv
    import csv

    data_dir = str(tmp_path)
    pending_file = os.path.join(data_dir, "pending_india_founders.csv")
    _append_row_to_csv(
        pending_file,
        {
            "Name": "Founder",
            "Company": "TestCo",
            "Email": "founder@testco.in",
            "Role": "SDE Intern",
            "Subject": "Subject",
            "Resume": "resume_1.pdf",
            "Campaign": "India Founders Outreach",
            "Status": "DRAFTED",
            "Date Created": "2026-10-21"
        },
        ["Name", "Company", "Email", "Role", "Subject", "Resume", "Campaign", "Status", "Date Created"]
    )

    draft = EmailDraft(
        email="founder@testco.in",
        name="Founder",
        company="TestCo",
        role="SDE Intern",
        subject="Subject",
        body="Body",
        selected_resume="resume_1.pdf",
        resume_reason="test",
        status="SENT"
    )

    sync_trackers_on_send(data_dir, draft, "2026-10-21T20:00:00")

    # Verify sent files created
    sent_india_file = os.path.join(data_dir, "sent_india_outreach.csv")
    assert os.path.exists(sent_india_file)
    with open(sent_india_file, "r", encoding="utf-8") as f:
        content = f.read()
        assert "founder@testco.in" in content
        assert "SENT" in content

    # Verify removed from pending
    with open(pending_file, "r", encoding="utf-8") as f:
        pending_content = f.read()
        assert "founder@testco.in" not in pending_content


def test_dual_mailbox_config_and_round_robin(monkeypatch, tmp_path):
    from src.config import load_config
    from src.scheduler import plan_daily_batch

    monkeypatch.setenv("SMTP_EMAIL_1", "acct1@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD_1", "pw1")
    monkeypatch.setenv("SMTP_EMAIL_2", "acct2@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD_2", "pw2")
    monkeypatch.setenv("DAILY_INITIAL_LIMIT_PER_ACCOUNT", "15")
    monkeypatch.setenv("DAILY_FOLLOWUP_LIMIT_PER_ACCOUNT", "15")
    for idx in (1, 2):
        monkeypatch.delenv(f"SMTP_INITIAL_LIMIT_{idx}", raising=False)
        monkeypatch.delenv(f"SMTP_FOLLOWUP_LIMIT_{idx}", raising=False)

    cfg = load_config(base_dir=str(tmp_path))
    assert len(cfg.active_smtp_accounts) == 2
    assert cfg.active_smtp_accounts[0].email == "acct1@gmail.com"
    assert cfg.active_smtp_accounts[1].email == "acct2@gmail.com"

    # 35 pending leads -> capped at 15 + 15 = 30 initial today via round-robin
    rows = [
        {"name": f"Lead {i}", "email": f"lead{i}@co{i}.com", "company": f"Co{i}", "status": "PENDING"}
        for i in range(35)
    ]
    # Add 2 sent leads due for 2-day follow-up from different original mailboxes
    rows.append({
        "name": "Past1",
        "email": "past1@old1.com",
        "company": "Old1",
        "status": "SENT",
        "sender_email": "acct2@gmail.com",
        "sent_at": "2026-12-07T10:00:00",
        "followup_due_date": "2026-12-09",
        "followup_status": "PENDING",
        "message_id": "<m1@gmail.com>",
    })
    rows.append({
        "name": "Past2",
        "email": "past2@old2.com",
        "company": "Old2",
        "status": "SENT",
        "sender_email": "acct1@gmail.com",
        "sent_at": "2026-12-07T11:00:00",
        "followup_due_date": "2026-12-09",
        "followup_status": "PENDING",
        "message_id": "<m2@gmail.com>",
    })

    plan = plan_daily_batch(
        config=cfg,
        rows=rows,
        history={},
        do_not_contact=set(),
        target_date="2026-12-09",
        dry_run=False,
    )
    assert len(plan["queued_initial"]) == 30
    acct1_init = [r for r in plan["queued_initial"] if r[1] == "acct1@gmail.com"]
    acct2_init = [r for r in plan["queued_initial"] if r[1] == "acct2@gmail.com"]
    assert len(acct1_init) == 15
    assert len(acct2_init) == 15

    # Follow-ups must route to exact original sender mailbox
    fu_map = {rows[idx]["email"]: sender for idx, sender in plan["queued_followups"]}
    assert fu_map["past1@old1.com"] == "acct2@gmail.com"
    assert fu_map["past2@old2.com"] == "acct1@gmail.com"


def test_xlsx_ingestion_with_preamble_and_filters(tmp_path):
    import pandas as pd
    from src.clean_leads import ingest_leads_to_active_campaign

    xlsx_path = str(tmp_path / "batch.xlsx")
    raw_rows = [
        ["Tracker Title", None, None, None],
        [None, None, None, None],
        ["S.No", "Company", "Contact Name", "Email Address"],
        [1, "Alpha", "Alice", "alice@alpha.ai"],
        [2, "Alpha", "Alice Dup", "alice@alpha.ai"],
        [3, "SentCo", "Bob", "bob@sentco.com"],
        [4, "BlockedCo", "Charlie", "charlie@blockeddomain.com"],
        [5, "BadEmailCo", "Dan", "not-an-email"],
        ["Total", 5, None, None],
    ]
    pd.DataFrame(raw_rows).to_excel(xlsx_path, index=False, header=False)

    hist_path = str(tmp_path / "send_history.json")
    with open(hist_path, "w", encoding="utf-8") as f:
        json.dump({"bob@sentco.com": {"status": "SENT"}}, f)

    dnc_path = str(tmp_path / "do_not_contact.txt")
    with open(dnc_path, "w", encoding="utf-8") as f:
        f.write("blockeddomain.com\n")

    active_path = str(tmp_path / "active_campaign.csv")
    stats = ingest_leads_to_active_campaign(
        input_path=xlsx_path,
        active_campaign_path=active_path,
        send_history_path=hist_path,
        do_not_contact_path=dnc_path,
    )
    assert stats["total_rows_read"] == 5
    assert stats["duplicates_removed"] == 1
    assert stats["already_sent_skipped"] == 1
    assert stats["do_not_contact_skipped"] == 1
    assert stats["invalid_emails_skipped"] == 1
    assert stats["final_ready_count"] == 1


def test_lead_finder_patterns_and_dedup(monkeypatch, tmp_path):
    from src import lead_finder

    assert lead_finder.extract_domain("https://www.AcmeAI.io/careers") == "acmeai.io"
    patterns = lead_finder.generate_email_patterns("Jane Doe", "acmeai.io")
    assert patterns[0] == "jane@acmeai.io"
    assert "jane.doe@acmeai.io" in patterns

    # Mock external network calls + MX lookup
    monkeypatch.setattr(
        lead_finder,
        "fetch_yc_companies",
        lambda **kwargs: [{
            "source": "YC (W25)",
            "company_hint": "AcmeAI",
            "domain_hint": "acmeai.io",
            "location_hint": "Remote",
            "snippet": "Company: AcmeAI\nBatch: W25\nOne-liner: AI agents for GTM\nHeadline: AcmeAI raises Seed",
            "url": "https://acmeai.io",
        }]
    )
    monkeypatch.setattr(lead_finder, "fetch_funding_rss", lambda **kwargs: [])
    monkeypatch.setattr(lead_finder, "verify_domain_mx", lambda domain, cache=None: (True, "verified_mx"))

    out_csv = str(tmp_path / "discovered_leads_2026_12_09.csv")
    res1 = lead_finder.discover_leads(source="all", limit=5, force_mock=True, output_path=out_csv)
    assert res1["appended_count"] == 1
    assert res1["verified_mx"] == 1

    # Running again should deduplicate against existing CSV
    res2 = lead_finder.discover_leads(source="all", limit=5, force_mock=True, output_path=out_csv)
    assert res2["appended_count"] == 0
    assert res2["skipped_duplicate_or_blocked"] == 1


def test_cv5_python_fastapi_selection_and_human_signature():
    from src.config import load_config
    from src.pdf_parser import load_resume_profiles
    from src.email_generator import _pick_heuristic_resume, generate_email_for_lead

    cfg = load_config()
    profiles = load_resume_profiles(cfg.resumes_dir, cfg.config_dir)
    assert "Kritik_Jain_CV5.pdf" in profiles

    py_lead = Lead(
        name="Priya",
        email="priya@uplabh.com",
        company="Uplabh",
        role="Backend Intern (Python/Django)",
        category="Generic Hiring Inbox",
    )
    assert _pick_heuristic_resume(py_lead, profiles) == "Kritik_Jain_CV5.pdf"

    draft = generate_email_for_lead(py_lead, profiles, cfg.sender_profile, model="mock")
    assert draft.selected_resume == "Kritik_Jain_CV5.pdf"
    assert "Warmly,\nKritik Jain" in draft.body
    assert "[GitHub](" in draft.body and "[Portfolio](" in draft.body and "[LinkedIn](" in draft.body
    assert "B.Tech in Information Technology" not in draft.body


