"""Cold email generation engine following Ankur Tyagi's cold outreach principles."""
import json
import uuid
from typing import Dict, Any, Optional, Tuple
from datetime import datetime
from src.models import Lead, EmailDraft, ResumeProfile, SenderProfile
from src.quality_checker import evaluate_email_quality
from src.llm import call_llm
from src.logger import get_logger

logger = get_logger()


def _format_salutation_name(name: str) -> str:
    """Use full '<Company> Team' for team/generic names, otherwise first name."""
    clean = (name or "").strip()
    if not clean:
        return "there"
    if any(w in clean.lower() for w in ["team", "recruiting", "hiring", "careers", "hr"]):
        return clean
    return clean.split()[0]


def _pick_heuristic_resume(lead: Lead, resume_profiles: Dict[str, ResumeProfile]) -> str:
    """Select the best matching resume filename from available profiles using domain keywords."""
    if not resume_profiles:
        return "Kritik_Jain_CV5.pdf"

    available = list(resume_profiles.keys())
    lead_txt = f"{lead.company} {lead.role} {lead.notes}".lower()

    # 1. Python / FastAPI / Django / Full-Stack -> CV5
    if any(k in lead_txt for k in [
        "python", "fastapi", "django", "flask", "uvicorn",
        "full-stack", "fullstack", "full stack", "reactjs", "react"
    ]):
        for r_file, prof in resume_profiles.items():
            if "cv5" in r_file.lower() or "fastapi" in prof.resume_name.lower():
                return r_file

    # 2. Computer Vision / Research / Deep Learning -> CV4
    if any(k in lead_txt for k in ["computer vision", "vision", "yolo", "research", "deep learning", "robotics"]):
        for r_file, prof in resume_profiles.items():
            if "vision" in prof.resume_name.lower() or "research" in prof.resume_name.lower() or "cv4" in r_file.lower():
                return r_file

    # 3. Applied AI / LLM / GenAI / Voice AI / Agentic AI -> CV3
    if any(k in lead_txt for k in [
        "ai", "llm", "rag", "agent", "agentic", "genai", "generative ai",
        "voice ai", "machine learning", "ml", "nlp", "fde"
    ]):
        for r_file, prof in resume_profiles.items():
            if "applied ai" in prof.resume_name.lower() or "llm" in prof.resume_name.lower() or "cv3" in r_file.lower():
                return r_file

    # 4. Node.js / Express / JS Web Platform -> CV2
    if any(k in lead_txt for k in ["node", "express", "javascript", "typescript", "web platform", "frontend"]):
        for r_file, prof in resume_profiles.items():
            if "node" in prof.resume_name.lower() or "cv2" in r_file.lower():
                return r_file

    # 5. Go / Cloud Native / Distributed Backend / General SDE -> CV
    for r_file, prof in resume_profiles.items():
        if "distributed" in prof.resume_name.lower() or r_file.lower() == "kritik_jain_cv.pdf":
            return r_file

    return available[0]


def build_unified_generation_prompt(
    lead: Lead,
    resume_profiles: Dict[str, ResumeProfile],
    sender: SenderProfile,
    company_context: Dict[str, str],
    sender_email_override: Optional[str] = None,
) -> str:
    """Construct a unified prompt that selects the optimal resume and writes the cold email in one call."""
    salutation_name = _format_salutation_name(lead.name)
    degree = sender.education.get("degree", "B.Tech in Information Technology")
    institution = sender.education.get("institution", "IIIT Bhopal")
    reply_email = sender_email_override or sender.email

    resumes_summary = {}
    for filename, prof in resume_profiles.items():
        resumes_summary[filename] = {
            "name": prof.resume_name,
            "target": prof.target_profile,
            "skills": prof.key_skills[:6],
            "experiences": prof.strongest_experiences[:2],
            "projects": prof.strongest_projects[:2]
        }

    default_resume = next(iter(resume_profiles.keys()), "Kritik_Jain_CV.pdf")

    prompt = f"""
You are an expert cold outreach copywriter writing a high-impact, human, 1-on-1 cold email for an engineering internship/new-grad opportunity for {sender.name}.

CANDIDATE PROFILE:
Name: {sender.name}
Background: Final-year {degree} student at {institution} (strictly state Information Technology, never Computer Science).
Portfolio: {sender.links.get('portfolio')} | GitHub: {sender.links.get('github')} | LinkedIn: {sender.links.get('linkedin')}

AVAILABLE RESUMES:
{json.dumps(resumes_summary, indent=2)}

RECIPIENT & COMPANY DETAILS:
- Contact Name: {lead.name} (Address as 'Hi {salutation_name},')
- Role: {lead.role if lead.role else 'Engineering / Leadership / HR'}
- Company: {lead.company}
- Notes / Context: {lead.notes if lead.notes else 'None provided'}
- Scraped Company Info: {company_context.get('company_website_info', 'Not available')[:600]}
- Scraped Job Info: {company_context.get('job_posting_info', 'Not available')[:600]}

TASKS:
1. Select the SINGLE most appropriate resume filename from AVAILABLE RESUMES above for this company/role.
2. Write a short, concise, natural, very human cold email (55–90 words, 3–4 sentences):
   - Line 1 (Logical Context Hook): Connect directly to the specific role or what the company is building. Never say "I hope this email finds you well", "I noticed your emphasis on...", or "My name is...".
   - Line 2 (Concrete Proof Point): Share ONE crisp, verifiable accomplishment from the selected resume that logically fits their stack (e.g., FastAPI/Uvicorn production workers or BlueChain async FastAPI APIs for Python/Full-Stack; IndiaMART Go + Langfuse LLM-as-a-Judge 89%->98.5% for AI/Voice/Backend; Nyay-Setu RAG for search/LLM).
   - Line 3 (Natural Ask): Simple, low-friction question asking if they're open to considering you for the role or a quick chat.
   - Tone: grounded, direct, sounds like a real final-year engineering student—zero corporate buzzwords ("revolutionary", "leverage", "synergy", "esteemed").
3. Generate 3 distinct natural subject lines (e.g. 'Backend systems at {lead.company} — quick question', 'Interested in what you are building at {lead.company}'). Pick the best one for the primary subject.
4. Append a clean signature:
Warmly,
{sender.name}

[GitHub]({sender.links.get('github', '')}) | [Portfolio]({sender.links.get('portfolio', '')}) | [LinkedIn]({sender.links.get('linkedin', '')})

OUTPUT FORMAT:
Return strictly a JSON object with this exact structure:
{{
  "recipient_name": "{lead.name}",
  "company": "{lead.company}",
  "role": "{lead.role}",
  "selected_resume": "{default_resume}",
  "resume_reason": "Brief 1-sentence explanation of why this resume was selected",
  "subject": "Primary chosen subject line",
  "alternative_subjects": [
    "Alternative subject 1",
    "Alternative subject 2",
    "Alternative subject 3"
  ],
  "email_body": "Full email text including salutation and signature",
  "personalization_signal": "Specific topic or tech hook referenced",
  "confidence": 0.95
}}
"""
    return prompt.strip()


def generate_followup_draft(
    name: str,
    company: str,
    role: str,
    original_subject: str,
    sender: SenderProfile,
    sender_email_override: Optional[str] = None,
    variant_idx: int = 0,
) -> Tuple[str, str]:
    """Generate a concise, polite 2-day follow-up subject and body."""
    salutation_name = _format_salutation_name(name)
    role_phrase = (role or "software engineering internship").strip().lower()
    reply_email = sender_email_override or sender.email
    portfolio = sender.links.get("portfolio", "https://kritikjain.in")
    github = sender.links.get("github", "https://github.com/kritik8")
    linkedin = sender.links.get("linkedin", "https://www.linkedin.com/in/kritik-jain-064350356/")

    fu_subject = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"

    signoff = (
        f"Warmly,\n{sender.name}\n\n"
        f"[GitHub]({github}) | [Portfolio]({portfolio}) | [LinkedIn]({linkedin})"
    )

    v = variant_idx % 3
    if v == 0:
        body = (
            f"Hi {salutation_name},\n\n"
            f"Wanted to quickly follow up on my earlier note regarding {role_phrase} opportunities at {company}.\n\n"
            f"My resume is attached again in case it's helpful—happy to share more details or jump on a quick call if the team is hiring.\n\n"
            f"{signoff}"
        )
    elif v == 1:
        body = (
            f"Hi {salutation_name},\n\n"
            f"Bumping my earlier email about {role_phrase} roles at {company} in case it got buried this week.\n\n"
            f"Would love to know if there's an engineering team where my Go/Python/AI background could add value. Thanks for your time!\n\n"
            f"{signoff}"
        )
    else:
        body = (
            f"Hi {salutation_name},\n\n"
            f"Checking in briefly on my note from earlier this week regarding {role_phrase} openings at {company}.\n\n"
            f"Please let me know if you're open to a short chat or if there's someone else on the engineering team I should reach out to.\n\n"
            f"{signoff}"
        )

    return fu_subject, body


def generate_email_for_lead(
    lead: Lead,
    resume_profiles: Dict[str, ResumeProfile],
    sender: SenderProfile,
    company_context: Optional[Dict[str, str]] = None,
    model: str = "google/gemini-3-flash-preview",
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    sender_email_override: Optional[str] = None,
) -> EmailDraft:
    """Generate and validate a single cold email draft for a lead in a unified single LLM call."""
    context = company_context or {}
    fallback_resume = _pick_heuristic_resume(lead, resume_profiles)

    prompt = build_unified_generation_prompt(
        lead=lead,
        resume_profiles=resume_profiles,
        sender=sender,
        company_context=context,
        sender_email_override=sender_email_override,
    )

    fallback_data = {
        "name": lead.name,
        "email": lead.email,
        "company": lead.company,
        "role": lead.role,
        "notes": lead.notes,
        "selected_resume": fallback_resume,
    }

    try:
        response = call_llm(
            prompt=prompt,
            system_prompt="You are a high-conviction cold outreach copywriter. Output strictly valid JSON.",
            model=model,
            api_key=api_key,
            api_base=api_base,
            temperature=0.3,
            fallback_mock_data=fallback_data
        )
    except Exception as e:
        logger.error(f"Failed to generate email for {lead.email}: {e}")
        response = fallback_data

    selected_resume = response.get("selected_resume") or fallback_resume
    if not selected_resume.endswith(".pdf"):
        selected_resume += ".pdf"
    if resume_profiles and selected_resume not in resume_profiles:
        selected_resume = fallback_resume

    resume_reason = response.get("resume_reason") or f"Matched technical profile to {lead.company}."
    subject = response.get("subject") or f"Exploring engineering opportunities at {lead.company}"
    alt_subjects = response.get("alternative_subjects") or [subject]
    body = response.get("email_body") or ""
    personalization_sig = response.get("personalization_signal") or lead.notes or lead.company
    confidence = float(response.get("confidence", 0.92))

    fu_subject, fu_body = generate_followup_draft(
        name=lead.name,
        company=lead.company,
        role=lead.role or "",
        original_subject=subject,
        sender=sender,
        sender_email_override=sender_email_override,
    )

    draft = EmailDraft(
        id=str(uuid.uuid4())[:8],
        email=lead.email,
        name=lead.name,
        company=lead.company,
        role=lead.role,
        subject=subject,
        alternative_subjects=alt_subjects,
        body=body,
        selected_resume=selected_resume,
        resume_reason=resume_reason,
        personalization_signal=personalization_sig,
        confidence=confidence,
        sender_email=sender_email_override,
        followup_subject=fu_subject,
        followup_body=fu_body,
        status="GENERATED",
        created_at=datetime.now().isoformat()
    )

    # Quality Control Pass
    quality = evaluate_email_quality(draft, lead)
    draft.quality_score = quality.quality_score
    draft.personalization_score = quality.personalization_score
    draft.quality_issues = quality.issues

    return draft
