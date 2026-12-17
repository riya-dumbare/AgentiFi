"""ReportLab-based Sanction Letter PDF generator for AgentiFi."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


DEFAULT_TERMS_AND_CONDITIONS: tuple[str, ...] = (
    "1. This sanction is valid for 30 calendar days from the date of approval, subject to final disbursement verification.",
    "2. Disbursement is contingent upon execution of standard loan agreements, NACH/e-mandate setup, and absence of adverse credit events prior to disbursal.",
    "3. Interest is calculated on a monthly reducing-balance basis at the sanctioned rate per annum.",
    "4. Prepayment, foreclosure, and late-payment charges shall apply as per the AgentiFi Retail Lending Schedule of Charges.",
    "5. Any misrepresentation or concealment of material facts renders this sanction letter void ab initio.",
)


def build_secure_sanction_filename(application_id: str) -> str:
    """Create a non-guessable, path-safe PDF filename for private storage."""
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", application_id)[:32] or "APP"
    token = secrets.token_hex(12)
    return f"sanction_{safe_id}_{token}.pdf"


def generate_sanction_letter_pdf(
    *,
    output_dir: str | Path,
    sanction_id: str,
    application_id: str,
    applicant_name: str,
    loan_amount: float,
    interest_rate: float,
    loan_tenure_months: int,
    monthly_emi: float,
    approval_date: datetime,
    authorized_reviewer_name: str,
    authorized_reviewer_role: str,
    authorized_reviewer_id: str,
    loan_purpose: Optional[str] = None,
    terms_and_conditions: Optional[Iterable[str]] = None,
) -> tuple[Path, str]:
    """Render a professional AgentiFi PDF sanction letter and return (path, sha256)."""
    target_dir = Path(output_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = build_secure_sanction_filename(application_id)
    pdf_path = (target_dir / filename).resolve()
    if pdf_path.parent != target_dir:
        raise ValueError("Resolved sanction PDF path escaped target output directory.")

    styles = getSampleStyleSheet()
    brand_style = ParagraphStyle(
        "AgentiFiBrand",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        textColor=colors.HexColor("#0F2942"),
        spaceAfter=2,
    )
    subtitle_style = ParagraphStyle(
        "AgentiFiSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        textColor=colors.HexColor("#4B5563"),
        spaceAfter=10,
    )
    heading_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        textColor=colors.HexColor("#0F2942"),
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "BodyTextCustom",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor("#1F2937"),
    )
    footer_style = ParagraphStyle(
        "FooterStyle",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=8,
        textColor=colors.HexColor("#6B7280"),
    )

    approval_utc = (
        approval_date.astimezone(timezone.utc)
        if approval_date.tzinfo
        else approval_date.replace(tzinfo=timezone.utc)
    )
    approval_str = approval_utc.strftime("%d %b %Y, %H:%M UTC")

    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"AgentiFi Sanction Letter - {application_id}",
        author="AgentiFi Retail Lending Copilot",
    )

    elements = [
        Paragraph("AgentiFi", brand_style),
        Paragraph(
            "Agentic AI Retail Lending Copilot | Confidential Loan Sanction Letter",
            subtitle_style,
        ),
        HRFlowable(
            width="100%",
            thickness=1.5,
            color=colors.HexColor("#0F2942"),
            spaceAfter=12,
        ),
        Paragraph(
            f"<b>Sanction Reference:</b> {sanction_id} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<b>Application ID:</b> {application_id}",
            body_style,
        ),
        Spacer(1, 4),
        Paragraph(f"<b>Approval Date:</b> {approval_str}", body_style),
        Spacer(1, 10),
        Paragraph(f"Dear {applicant_name},", body_style),
        Spacer(1, 6),
        Paragraph(
            "We are pleased to inform you that following underwriting, compliance "
            "arbitration, and authorized credit review, your retail loan application "
            "has been sanctioned under the terms summarized below:",
            body_style,
        ),
        Paragraph("Sanctioned Facility Terms", heading_style),
    ]

    table_data = [
        ["Parameter", "Sanctioned Value"],
        ["Application ID", application_id],
        ["Applicant Name", applicant_name],
        ["Loan Purpose", loan_purpose or "Retail Personal Facility"],
        ["Sanctioned Loan Amount", f"INR {loan_amount:,.2f}"],
        ["Interest Rate (p.a.)", f"{interest_rate:.2f}% (Reducing Balance)"],
        ["Loan Tenure", f"{loan_tenure_months} Months"],
        ["Monthly EMI", f"INR {monthly_emi:,.2f}"],
        ["Approval Date", approval_str],
    ]

    table = Table(table_data, colWidths=[65 * mm, 100 * mm], hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F2942")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#F8FAFC")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F9")]),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(table)
    elements.append(Spacer(1, 10))

    elements.append(Paragraph("Terms and Conditions", heading_style))
    terms = list(terms_and_conditions or DEFAULT_TERMS_AND_CONDITIONS)
    for term in terms:
        elements.append(Paragraph(term, body_style))
        elements.append(Spacer(1, 3))

    elements.append(Paragraph("Authorized Sign-Off", heading_style))
    elements.append(
        Paragraph(
            f"<b>Authorized Reviewer:</b> {authorized_reviewer_name} "
            f"({authorized_reviewer_role}, ID: {authorized_reviewer_id})",
            body_style,
        )
    )
    elements.append(Spacer(1, 10))
    elements.append(
        Paragraph(
            "CONFIDENTIAL: Issued strictly for the named applicant upon authorized approval. "
            "Integrity verifiable via SHA-256 registry.",
            footer_style,
        )
    )

    doc.build(elements)

    sha256_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    return pdf_path, sha256_hash
