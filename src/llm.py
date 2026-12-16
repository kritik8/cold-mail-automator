"""LiteLLM integration with structured JSON generation and fallback mock mode."""
import os
import json
import re
from typing import Dict, Any, Optional
from src.logger import get_logger

logger = get_logger()

# Attempt importing litellm (use local cost map to avoid slow remote GitHub fetch on startup)
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
try:
    import litellm
    # Suppress verbose litellm logs
    litellm.suppress_debug_info = True
    HAS_LITELLM = True
except ImportError:
    HAS_LITELLM = False


def clean_json_response(raw_response: str) -> Dict[str, Any]:
    """Strip markdown code fences and extract valid JSON."""
    text = raw_response.strip()
    
    # Remove markdown codeblocks ```json ... ```
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()

    # Try finding JSON bracket bounds if extra preamble exists
    start_idx = text.find("{")
    end_idx = text.rfind("}")
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        text = text[start_idx:end_idx+1]

    return json.loads(text)


def mock_generate_email(lead_data: Dict[str, Any], sender_name: str = "Kritik Jain") -> Dict[str, Any]:
    """Generate concise, natural, human-sounding cold email drafts tailored to role, resume, and recipient type."""
    import hashlib

    name = (lead_data.get("name") or "").strip()
    company = (lead_data.get("company") or "your team").strip()
    role = (lead_data.get("role") or "").strip()
    notes = (lead_data.get("notes") or "").lower()
    email = (lead_data.get("email") or "").strip().lower()
    selected_resume = lead_data.get("selected_resume", "Kritik_Jain_CV5.pdf")

    is_team_inbox = (
        not name
        or any(w in name.lower() for w in ["team", "recruiting", "hiring", "careers", "hr"])
        or (email and email.split("@", 1)[0] in {"hr", "careers", "career", "jobs", "hiring", "support", "contact", "info", "founders", "talent", "internship", "connect", "admin", "official", "hello"})
    )
    salutation_name = f"{company} team" if is_team_inbox else name.split()[0]

    role_phrase = role if role else "software engineering intern"
    role_low = role_phrase.lower()
    text_ctx = f"{role_low} {notes} {company.lower()}"
    variant = int(hashlib.md5(f"{company}|{email}".encode("utf-8")).hexdigest(), 16) % 3

    sig_block = (
        f"Warmly,\n{sender_name}\n\n"
        f"[GitHub](https://github.com/kritik8) | [Portfolio](https://kritikjain.in) | [LinkedIn](https://www.linkedin.com/in/kritik-jain-064350356/)"
    )

    if "cv5" in selected_resume.lower() or any(k in text_ctx for k in ["python", "fastapi", "django", "full-stack", "fullstack", "full stack", "react"]):
        if variant == 0:
            subject = f"{role_phrase} at {company} — Kritik Jain"
            opener = f"I saw the {role_phrase} opening at {company} and wanted to reach out directly with my resume attached."
            proof = (
                "I'm a final-year B.Tech IT student at IIIT Bhopal (9.64 CGPA). During my SDE internship at IndiaMART, "
                "I shipped production ML services on GPU-backed FastAPI/Uvicorn workers, and I also built BlueChain—an async Python/FastAPI backend with ReactJS and 5+ REST APIs."
            )
            ask = "Would you be open to a quick chat or considering my profile if the role is still open?"
        elif variant == 1:
            subject = f"Reaching out for {role_phrase} at {company}"
            opener = f"Writing to throw my hat in the ring for the {role_phrase} role at {company}."
            proof = (
                "I'm finishing my B.Tech in IT at IIIT Bhopal and spent this past summer at IndiaMART deploying Python/FastAPI production workers and Go audit pipelines. "
                "Outside work, I built BlueChain using async FastAPI REST APIs and ReactJS."
            )
            ask = "Happy to share code or jump on a brief call if you're currently interviewing."
        else:
            subject = f"Python / Full-Stack engineering at {company}"
            opener = f"Quick note regarding {role_phrase} opportunities at {company}."
            proof = (
                "I'm a final-year B.Tech IT student at IIIT Bhopal with hands-on experience shipping FastAPI/Uvicorn workers at IndiaMART "
                "and building full-stack async Python + React apps like BlueChain."
            )
            ask = f"Are you still taking applications for {role_phrase} on your team?"
        reason = "Role emphasizes Python/FastAPI/Full-Stack; matched Python/FastAPI-centered resume (Kritik_Jain_CV5.pdf)."
        sig = "Python, FastAPI, and full-stack product engineering"

    elif "cv3" in selected_resume.lower() or "resume_1" in selected_resume or any(k in text_ctx for k in ["ai", "llm", "rag", "agent", "voice", "genai"]):
        is_voice = "voice" in text_ctx or "audio" in text_ctx or "call" in text_ctx
        if is_voice:
            subject = f"{role_phrase} at {company} — quick note"
            opener = f"Reached out after seeing {company}'s work on voice AI—looks right up my alley for the {role_phrase} role."
            proof = (
                "I'm a final-year B.Tech IT student at IIIT Bhopal. At IndiaMART, I built the Go backend for a call-summary AI auditor "
                "evaluating call audio and transcripts with Langfuse and LLM-as-a-Judge, taking accuracy from 89% to 98.5%."
            )
            ask = "Would love to connect briefly if you're still looking for interns on the voice/backend side."
        elif variant == 0:
            subject = f"{role_phrase} at {company} — Kritik Jain"
            opener = f"Writing to share my resume for the {role_phrase} role at {company}."
            proof = (
                "I'm a final-year B.Tech IT student at IIIT Bhopal. At IndiaMART, I built an automated Go + Langfuse LLM-as-a-Judge auditor "
                "across 5,000+ cases (raising accuracy from 89% to 98.5%) and deployed NLP models on FastAPI workers."
            )
            ask = "Are you open to a quick conversation if the team is still hiring?"
        elif variant == 1:
            subject = f"Applied AI & backend work for {company}"
            opener = f"Wanted to reach out directly about the {role_phrase} position at {company}."
            proof = (
                "I'm in my final year of B.Tech IT at IIIT Bhopal (9.64 CGPA). My recent work includes shipping production LLM evaluation pipelines "
                "at IndiaMART with Langfuse/OpenTelemetry and building Nyay-Setu, a low-latency RAG retrieval backend."
            )
            ask = "Let me know if you'd be open to considering me for the role."
        else:
            subject = f"Quick note on {role_phrase} at {company}"
            opener = f"Saw that {company} is hiring for {role_phrase} and wanted to send a short note with my resume."
            proof = (
                "At IndiaMART, I owned an LLM evaluation pipeline (89% -> 98.5% accuracy) and deployed embedding models on GPU-backed FastAPI workers. "
                "I've also built RAG retrieval and multimodal pipelines from scratch."
            )
            ask = "Would you be open to a quick chat this week?"
        reason = "Role focuses on Applied AI/LLMs/Voice/Agents; matched Applied AI & LLM Systems resume (Kritik_Jain_CV3.pdf)."
        sig = "LLM evaluation, Langfuse, and FastAPI AI workers"

    elif "cv4" in selected_resume.lower() or any(k in text_ctx for k in ["vision", "yolo", "research", "deep learning"]):
        subject = f"{role_phrase} at {company} — Kritik Jain"
        opener = f"Reaching out regarding {role_phrase} opportunities at {company}."
        proof = (
            "I'm a final-year B.Tech IT student at IIIT Bhopal (9.64 CGPA) with applied ML and CV experience—from building YOLO perception pipelines "
            "and KYC face verification (97.6% accuracy) at Qriocity to shipping GPU-backed FastAPI ML workers at IndiaMART."
        )
        ask = "Would you be open to a brief chat if you're considering early-career engineers or interns?"
        reason = "Role emphasizes ML research / Computer Vision; matched ML & CV Research resume (Kritik_Jain_CV4.pdf)."
        sig = "Computer vision, applied ML, and research"

    elif "cv2" in selected_resume.lower() or any(k in text_ctx for k in ["node", "express", "javascript", "typescript"]):
        subject = f"{role_phrase} at {company} — Kritik Jain"
        opener = f"Wanted to share my resume for the {role_phrase} opening at {company}."
        proof = (
            "I'm a final-year B.Tech IT student at IIIT Bhopal. I recently built Nyay-Setu in Node.js/Express.js with semantic vector search "
            "and spent the summer at IndiaMART building Go/FastAPI production services."
        )
        ask = "Are you still open to bringing on an intern or junior engineer for this team?"
        reason = "Role aligns with Node.js/Web APIs; matched Node.js & Web APIs resume (Kritik_Jain_CV2.pdf)."
        sig = "Node.js/Express APIs and backend engineering"

    else:
        if variant == 0:
            subject = f"{role_phrase} at {company} — Kritik Jain"
            opener = f"I came across the {role_phrase} role at {company} and wanted to send a quick note."
            proof = (
                "I'm a final-year B.Tech IT student at IIIT Bhopal (9.64 CGPA, CodeChef 4-star). At IndiaMART, I built a Go backend audit service "
                "instrumented with OpenTelemetry and BigQuery, plus async FastAPI workers handling production traffic."
            )
            ask = "Would you be open to considering me if you're still hiring for the team?"
        elif variant == 1:
            subject = f"Backend / SDE engineering at {company}"
            opener = f"Reaching out directly to express interest in {role_phrase} at {company}."
            proof = (
                "I'm wrapping up my B.Tech in IT at IIIT Bhopal and interned at IndiaMART, where I owned Go backend pipelines "
                "with OpenTelemetry/BigQuery observability and deployed FastAPI services."
            )
            ask = "Happy to share more or hop on a quick call if my background fits what you need."
        else:
            subject = f"Quick question about {role_phrase} at {company}"
            opener = f"Wanted to drop a quick note regarding {role_phrase} openings at {company}."
            proof = (
                "I'm a final-year IT undergrad at IIIT Bhopal with production internship experience in Go, Python/FastAPI, and distributed APIs at IndiaMART, "
                "alongside 900+ DSA problems solved."
            )
            ask = "Is the team still open to taking on engineering interns?"
        reason = "Role emphasizes Backend/Cloud/General SDE; matched Backend & Distributed Systems resume (Kritik_Jain_CV.pdf)."
        sig = "Go/Python backend services and production observability"

    body = f"Hi {salutation_name},\n\n{opener} {proof}\n\n{ask}\n\n{sig_block}"
    alt_subjects = [
        f"Quick note on {role_phrase} at {company}",
        f"{company} — {role_phrase} (Kritik Jain)",
        f"Interested in {role_phrase} at {company}",
    ]

    return {
        "recipient_name": name or salutation_name,
        "company": company,
        "role": role,
        "subject": subject,
        "alternative_subjects": alt_subjects,
        "email_body": body,
        "selected_resume": selected_resume,
        "resume_reason": reason,
        "personalization_signal": sig,
        "confidence": 0.92,
    }


def call_llm(
    prompt: str,
    system_prompt: str = "You are an expert technical career advisor and email copywriter.",
    model: str = "google/gemini-3-flash-preview",
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    temperature: float = 0.2,
    fallback_mock_data: Optional[Dict[str, Any]] = None,
    fallback_response: Optional[Any] = None,
) -> Any:
    """Call LLM via LiteLLM with structured JSON parsing and graceful fallback."""
    # Check if we should run in mock mode
    is_mock = (
        not api_key and
        not api_base and
        not os.getenv("GEMINI_API_KEY") and
        not os.getenv("OPENAI_API_KEY") and
        not os.getenv("ANTHROPIC_API_KEY") and
        not os.getenv("GROQ_API_KEY")
    ) or (model.lower() == "mock")

    if is_mock or not HAS_LITELLM:
        if fallback_response is not None:
            logger.info("Operating in Mock LLM mode. Returning provided fallback response.")
            return fallback_response
        if fallback_mock_data:
            logger.info("Operating in Mock LLM mode (no API key configured). Generating deterministic high-quality draft.")
            return mock_generate_email(fallback_mock_data)
        return {
            "selected_resume": "Kritik_Jain_CV.pdf",
            "reason": "Default track matched in mock mode",
            "confidence": 0.90
        }

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt}
    ]

    try:
        # If proxy URL is provided, ensure OpenAI-compatible prefix for LiteLLM
        model_name = model
        if api_base and not any(model_name.startswith(p) for p in ["openai/", "custom_openai/", "litellm_proxy/", "azure/", "anthropic/"]):
            model_name = f"openai/{model_name}"

        kwargs = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
            "timeout": float(os.getenv("LITELLM_TIMEOUT", "15")),
        }
        if api_key:
            kwargs["api_key"] = api_key
        if api_base:
            kwargs["api_base"] = api_base

        response = litellm.completion(**kwargs)
        raw_text = response.choices[0].message.content.strip()
        return clean_json_response(raw_text)
    except Exception as e:
        logger.warning(f"LiteLLM call failed ({e}). Falling back to deterministic generation.")
        if fallback_response is not None:
            return fallback_response
        if fallback_mock_data:
            return mock_generate_email(fallback_mock_data)
        raise e
