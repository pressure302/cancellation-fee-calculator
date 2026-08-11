import json
import mimetypes
import os
import re
import threading
import traceback
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from calendar import monthrange
from pathlib import Path
from tkinter import Tk, Toplevel, StringVar, Text, END, BOTH, LEFT, RIGHT, X, filedialog, messagebox
from tkinter import ttk

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None


APP_DIR = Path(__file__).resolve().parent
USER_DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CancellationFeeCalculator"
DATA_FILE = USER_DATA_DIR / "accounts.json"
SETTINGS_FILE = USER_DATA_DIR / "settings.json"
OPENAI_API_BASE = "https://api.openai.com/v1"
DOCUMENT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".csv", ".xlsx", ".docx"}
STATUSES = ["In Progress", "Waived", "Paid In Full", "Partial Payment", "Rejected", "Collections"]
ATTEMPT_STATUSES = ["Pending", "Cleared", "Reject"]
COLORS = {
    "bg": "#f4f7fb",
    "panel": "#ffffff",
    "sidebar": "#edf2f7",
    "border": "#d8e1ec",
    "text": "#172033",
    "muted": "#65748b",
    "accent": "#2563eb",
    "accent_dark": "#1d4ed8",
    "field": "#ffffff",
}
MONTH_LOOKUP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def desktop_path():
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            value, _kind = winreg.QueryValueEx(key, "Desktop")
        return Path(os.path.expandvars(value))
    except Exception:
        return Path(os.environ.get("USERPROFILE", Path.home())) / "Desktop"


DEFAULT_ACCOUNT_ROOT = desktop_path() / "Cancel Fees"
ACCOUNT_ROOT = DEFAULT_ACCOUNT_ROOT


FEE_FIELDS = [
    ("early_termination_fee", "Early Termination Fee"),
    ("applicable_fees", "Applicable Fees"),
    ("equipment_billing", "Equipment Billing"),
    ("annual_fee_1", "Annual Fee 1"),
    ("annual_fee_2", "Annual Fee 2"),
    ("lease_amounts", "Written Off / Charged Back Lease"),
    ("accelerated_fees", "Accelerated Fees"),
    ("unpaid_processing_fees", "Unpaid Processing Fees"),
]

APPLICABLE_LINE_FIELDS = [
    ("equipment_application", "Equipment Application"),
    ("file_build_fee", "File Build Fee"),
    ("programming_fee", "Programming Fee"),
    ("installation_fee", "Installation Fee"),
]


@dataclass
class Account:
    id: str
    dba: str
    merchant_id: str
    folder_name: str = ""
    status: str = "In Progress"
    reject_code: str = ""
    equipment_returned: bool = False
    mrf_signed_date: str = ""
    cancellation_date: str = ""
    contract_months: str = "36"
    contract_end_date: str = ""
    remaining_contract_months: str = ""
    notes: str = ""
    successful_billing_attempts: str = "0.00"
    billing_attempts: list = field(default_factory=list)
    documents: list = field(default_factory=list)
    extracted: dict = field(default_factory=dict)
    applicable_line_items: dict = field(default_factory=lambda: {key: "0.00" for key, _ in APPLICABLE_LINE_FIELDS})
    fees: dict = field(default_factory=lambda: {key: "0.00" for key, _ in FEE_FIELDS})

    def total(self) -> float:
        return sum(to_money(self.fees.get(key, "0")) for key, _ in FEE_FIELDS)

    def net_due(self) -> float:
        if self.status == "Waived":
            return 0.0
        return max(0.0, self.total() - self.total_cleared_billing())

    def total_cleared_billing(self) -> float:
        total = sum(
            to_money(item.get("amount", 0))
            for item in self.billing_attempts
            if normalize_attempt_status(item.get("status")) == "Cleared"
        )
        if not self.billing_attempts:
            total += to_money(self.successful_billing_attempts)
        return total

    def has_stale_pending_billing(self) -> bool:
        cutoff = date.today() - timedelta(days=14)
        for item in self.billing_attempts:
            if normalize_attempt_status(item.get("status")) != "Pending":
                continue
            billed_date = parse_date(item.get("date"))
            if billed_date and billed_date <= cutoff:
                return True
        return False

    @property
    def folder_path(self) -> Path:
        return ACCOUNT_ROOT / (self.folder_name or account_folder_name(self.dba, self.merchant_id))


def to_money(value) -> float:
    if value is None:
        return 0.0
    text = str(value).replace("$", "").replace(",", "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def money(value) -> str:
    return f"{to_money(value):.2f}"


def parse_date(value):
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%m/%d/%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def format_date(value):
    parsed = parse_date(value)
    return parsed.strftime("%m/%d/%Y") if parsed else str(value or "").strip()


def normalize_attempt_status(value):
    text = str(value or "").strip()
    legacy = {"Rejected": "Reject"}
    text = legacy.get(text, text)
    return text if text in ATTEMPT_STATUSES else "Pending"


def equipment_billing_is_supported(result):
    detail = result.get("equipment_billing_detail") or {}
    evidence = " ".join(
        f"{item.get('source', '')} {item.get('detail', '')}"
        for item in result.get("evidence", [])
        if item.get("field") == "equipment_billing"
    )
    text = " ".join(
        [
            str(detail.get("equipment", "")),
            str(detail.get("source", "")),
            evidence,
        ]
    ).lower()
    if not to_money(result.get("equipment_billing", 0)):
        return True
    suspicious_terms = [
        "early termination",
        " etf",
        "fee schedule",
        "applicable fee",
        "equipment application",
        "file build",
        "programming fee",
        "installation fee",
        "monthly payment",
        "iso deploy",
    ]
    if any(term in f" {text}" for term in suspicious_terms):
        return False
    support_terms = ["equipment placement", "retail value", "equipment billing", "equipment retail"]
    return any(term in text for term in support_terms)


def add_months(start_date, months):
    month_index = start_date.month - 1 + int(months)
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, monthrange(year, month)[1])
    return start_date.replace(year=year, month=month, day=day)


def contract_end_date(mrf_signed_date, contract_months):
    signed = parse_date(mrf_signed_date)
    if not signed:
        return ""
    try:
        months = int(float(str(contract_months or "0")))
    except ValueError:
        return ""
    if months <= 0:
        return ""
    return add_months(signed, months).strftime("%m/%d/%Y")


def remaining_contract_months(cancellation_date, end_date):
    cancel = parse_date(cancellation_date)
    end = parse_date(end_date)
    if not cancel or not end or cancel >= end:
        return 0
    return max(0, (end.year - cancel.year) * 12 + (end.month - cancel.month))


def month_number(value):
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text.isdigit():
        month = int(text)
        return month if 1 <= month <= 12 else None
    return MONTH_LOOKUP.get(text[:3], MONTH_LOOKUP.get(text))


def count_annual_billings(billing_month, cancellation_date, end_date):
    month = month_number(billing_month)
    cancel = parse_date(cancellation_date)
    end = parse_date(end_date)
    if not month or not cancel or not end:
        return 0

    count = 0
    # Future annuals begin with the calendar year after cancellation.
    for year in range(cancel.year + 1, end.year + 1):
        billing_date = date(year, month, 1)
        if cancel < billing_date <= end:
            count += 1
    return count


def applicable_line_key(name):
    normalized = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()
    if "equipment" in normalized and "application" in normalized:
        return "equipment_application"
    if "file" in normalized and "build" in normalized:
        return "file_build_fee"
    if "programming" in normalized:
        return "programming_fee"
    if "installation" in normalized:
        return "installation_fee"
    return None


def contract_months_from_result(result):
    chunks = [str(result.get("summary", ""))]
    for item in result.get("evidence", []):
        chunks.append(str(item.get("field", "")))
        chunks.append(str(item.get("source", "")))
        chunks.append(str(item.get("detail", "")))
    candidates = []
    for chunk in chunks:
        lowered = chunk.lower()
        if "contract" not in lowered and "term" not in lowered:
            continue
        for match in re.finditer(r"\b(\d{2,3})\s*months?\b", lowered):
            months = int(match.group(1))
            if 12 <= months <= 84:
                candidates.append(months)
    return max(candidates) if candidates else None


def result_text_chunks(result):
    chunks = [str(result.get("summary", ""))]
    for item in result.get("evidence", []):
        chunks.append(str(item.get("field", "")))
        chunks.append(str(item.get("source", "")))
        chunks.append(str(item.get("detail", "")))
    return chunks


def applicable_details_from_result_text(result):
    labels = [
        ("Equipment Application", "equipment_application"),
        ("File Build Fee", "file_build_fee"),
        ("Programming Fee", "programming_fee"),
        ("Installation Fee", "installation_fee"),
    ]
    found = {}
    for chunk in result_text_chunks(result):
        for label, key in labels:
            if key in found:
                continue
            loose_label = r"\s+".join(re.escape(part) for part in label.split())
            match = re.search(loose_label + r"\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", chunk, re.IGNORECASE)
            if match:
                found[key] = {
                    "fee_name": label,
                    "amount": to_money(match.group(1)),
                    "source": "Extracted from analysis evidence text",
                }
    return [item for _key, item in found.items()]


def velocity_etf_from_result_text(result):
    if not result.get("velocity_statement_header_present"):
        return None
    for chunk in result_text_chunks(result):
        match = re.search(
            r"early\s+termination\s+fee(?:\s+of)?(?:[^\$0-9]{0,250})\$?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            chunk,
            re.IGNORECASE,
        )
        if match:
            amount = to_money(match.group(1))
            if amount > 0:
                return amount
    return None


def velocity_etf_from_account_documents(account):
    if PdfReader is None:
        return None
    paths = []
    for doc in account.documents or []:
        path = Path(doc.get("path", ""))
        if path.suffix.lower() == ".pdf" and ("mrf" in path.name.lower() or doc.get("kind") == "MRF"):
            paths.append(path)
    if not paths and account.folder_path.exists():
        paths = [path for path in account.folder_path.glob("*.pdf") if "mrf" in path.name.lower()]
    for path in paths:
        try:
            reader = PdfReader(str(path))
        except Exception:
            continue
        for page in reader.pages:
            try:
                text = page.extract_text() or ""
            except Exception:
                continue
            match = re.search(
                r"early\s+termination\s+fee(?:\s+of)?(?:[^\$0-9]{0,250})\$?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
                " ".join(text.split()),
                re.IGNORECASE,
            )
            if match:
                amount = to_money(match.group(1))
                if amount > 0:
                    return amount
    return None


def normalize_applicable_amount(key, value):
    amount = to_money(value)
    # This printed MRF line is often a whole-dollar setup fee and can be read as .99 by OCR/model extraction.
    if key == "installation_fee" and abs((amount % 1) - 0.99) < 0.011:
        return float(int(amount))
    return amount


def account_folder_name(dba, merchant_id):
    return sanitize_folder_name(f"{dba.strip()} - {merchant_id.strip()}")


def sanitize_folder_name(value):
    cleaned = re.sub(r'[<>:"/\\|?*]+', "-", value).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or "Unnamed Account"


def parse_account_folder_name(folder_name):
    if " - " not in folder_name:
        return folder_name.strip(), ""
    dba, merchant_id = folder_name.rsplit(" - ", 1)
    return dba.strip(), merchant_id.strip()


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def account_from_dict(item):
    allowed = set(Account.__dataclass_fields__.keys())
    data = {key: value for key, value in item.items() if key in allowed}
    account = Account(**data)
    account.folder_name = account.folder_name or account_folder_name(account.dba, account.merchant_id)
    legacy_statuses = {"Billed": "In Progress", "Cleared": "Paid In Full"}
    account.status = legacy_statuses.get(account.status, account.status)
    account.status = account.status if account.status in STATUSES else "In Progress"
    account.fees = {key: money(account.fees.get(key, "0")) for key, _ in FEE_FIELDS}
    account.successful_billing_attempts = money(account.successful_billing_attempts)
    if not account.billing_attempts and to_money(account.successful_billing_attempts):
        account.billing_attempts = [
            {
                "amount": money(account.successful_billing_attempts),
                "date": "",
                "status": "Cleared",
            }
        ]
    account.billing_attempts = [
        {
            "amount": money(item.get("amount", 0)),
            "date": format_date(item.get("date", "")),
            "status": normalize_attempt_status(item.get("status")),
        }
        for item in account.billing_attempts
    ]
    account.applicable_line_items = {
        key: money(account.applicable_line_items.get(key, "0")) for key, _ in APPLICABLE_LINE_FIELDS
    }
    account.contract_end_date = account.contract_end_date or contract_end_date(account.mrf_signed_date, account.contract_months)
    account.remaining_contract_months = account.remaining_contract_months or str(
        remaining_contract_months(account.cancellation_date, account.contract_end_date)
    )
    return account


class OpenAIAnalyzer:
    def __init__(self, api_key, model):
        self.api_key = api_key.strip()
        self.model = model.strip() or "gpt-4.1-mini"

    def analyze(self, account, file_paths):
        if not self.api_key:
            raise RuntimeError("Add an OpenAI API key in Settings before analyzing documents.")
        file_ids = [self._upload_file(Path(path)) for path in file_paths]
        content = [
            {
                "type": "input_text",
                "text": self._prompt(account),
            }
        ]
        for file_id in file_ids:
            content.append({"type": "input_file", "file_id": file_id})

        body = {
            "model": self.model,
            "input": [{"role": "user", "content": content}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "cancellation_fee_analysis",
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "mrf_signed_date": {"type": "string"},
                            "contract_months": {"type": "number"},
                            "contract_end_date": {"type": "string"},
                            "mrf_page_2_present": {"type": "boolean"},
                            "velocity_statement_header_present": {"type": "boolean"},
                            "early_termination_fee": {"type": "number"},
                            "early_termination_fee_source": {
                                "type": "string",
                                "description": "Exact MPA page/source for ETF, or a note that ETF was waived because it was not listed on the MPA.",
                            },
                            "applicable_fees": {"type": "number"},
                            "applicable_fee_details": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "fee_name": {"type": "string"},
                                        "amount": {"type": "number"},
                                        "source": {"type": "string"},
                                    },
                                    "required": ["fee_name", "amount", "source"],
                                },
                            },
                            "equipment_billing": {"type": "number"},
                            "equipment_billing_detail": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "equipment": {"type": "string"},
                                    "retail_value": {"type": "number"},
                                    "source": {"type": "string"},
                                },
                                "required": ["equipment", "retail_value", "source"],
                            },
                            "annual_fee_1": {"type": "number"},
                            "annual_fee_2": {"type": "number"},
                            "lease_amounts": {"type": "number"},
                            "accelerated_fees": {"type": "number"},
                            "accelerated_fee_detail": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "monthly_average": {"type": "number"},
                                    "remaining_months": {"type": "number"},
                                    "excluded_fees": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                    },
                                    "calculation": {"type": "string"},
                                    "source": {"type": "string"},
                                },
                                "required": [
                                    "monthly_average",
                                    "remaining_months",
                                    "excluded_fees",
                                    "calculation",
                                    "source",
                                ],
                            },
                            "accelerated_statement_details": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "statement_period": {"type": "string"},
                                        "fees_charged": {"type": "number"},
                                        "ach_reject_fees": {"type": "number"},
                                        "pci_non_validation_fees": {"type": "number"},
                                        "eligible_fees": {"type": "number"},
                                        "source": {"type": "string"},
                                    },
                                    "required": [
                                        "statement_period",
                                        "fees_charged",
                                        "ach_reject_fees",
                                        "pci_non_validation_fees",
                                        "eligible_fees",
                                        "source",
                                    ],
                                },
                            },
                            "annual_fee_details": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "fee_name": {"type": "string"},
                                        "fee_amount": {"type": "number"},
                                        "billing_month": {"type": "string"},
                                        "remaining_billings": {"type": "number"},
                                        "total": {"type": "number"},
                                        "source": {"type": "string"},
                                    },
                                    "required": [
                                        "fee_name",
                                        "fee_amount",
                                        "billing_month",
                                        "remaining_billings",
                                        "total",
                                        "source",
                                    ],
                                },
                            },
                            "monthly_fees_last_12": {
                                "type": "array",
                                "items": {"type": "number"},
                            },
                            "statement_count_used": {"type": "number"},
                            "remaining_contract_months": {"type": "number"},
                            "confidence": {"type": "string"},
                            "summary": {"type": "string"},
                            "questions": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "evidence": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "field": {"type": "string"},
                                        "source": {"type": "string"},
                                        "detail": {"type": "string"},
                                    },
                                    "required": ["field", "source", "detail"],
                                },
                            },
                        },
                        "required": [
                            "mrf_signed_date",
                            "contract_months",
                            "contract_end_date",
                            "mrf_page_2_present",
                            "velocity_statement_header_present",
                            "early_termination_fee",
                            "early_termination_fee_source",
                            "applicable_fees",
                            "applicable_fee_details",
                            "equipment_billing",
                            "equipment_billing_detail",
                            "annual_fee_1",
                            "annual_fee_2",
                            "lease_amounts",
                            "accelerated_fees",
                            "accelerated_fee_detail",
                            "accelerated_statement_details",
                            "annual_fee_details",
                            "monthly_fees_last_12",
                            "statement_count_used",
                            "remaining_contract_months",
                            "confidence",
                            "summary",
                            "questions",
                            "evidence",
                        ],
                    },
                    "strict": True,
                }
            },
        }
        response = self._json_request("POST", "/responses", body)
        text = self._extract_text(response)
        if not text:
            raise RuntimeError("OpenAI returned no analysis text.")
        return json.loads(text)

    def _prompt(self, account):
        return (
            "You are helping a billing team calculate cancellation fees for a merchant account. "
            "Extract only amounts and dates supported by the uploaded application, MRF, merchant "
            "statements, residual reports, lease documents, or cancellation materials. "
            "Return all dates in MM/DD/YYYY format. Do not infer or extract a cancellation date; "
            "use the manually entered cancellation date below for timing calculations. "
            "Rules: Early Termination Fee is billable only if listed on the MPA. The MPA controls completely. "
            "Search the entire MPA, including later pages and fee/terms pages, for Early Termination Fee or ETF; "
            "it may appear near the end of the MPA rather than on page 1, including pages around page 8. "
            "If the MPA has a page 8, explicitly inspect page 8 before deciding ETF is missing. The ETF amount may "
            "be printed as a whole-dollar value without cents. "
            "MPA PDFs may be image-heavy or scanned, so inspect the page images visually if text extraction is sparse. "
            "Do not use the MRF as a fallback for ETF. "
            "If the complete MPA does not list an Early Termination Fee, set early_termination_fee to 0 even if "
            "the MRF lists one. In the evidence and summary, state the exact MPA page/source for ETF, or state that "
            "ETF was waived because it was not listed anywhere on the MPA. "
            "Only for merchant statement documents, check the top/header area of page 1. If a merchant statement "
            "has Velocity Business Solutions at the top of page 1, set velocity_statement_header_present to true, "
            "set accelerated_fees, annual_fee_1, and annual_fee_2 to 0, and use a 36 month contract term regardless of what "
            "the MRF says. Do not set this flag from MRFs, applications, residual reports, or mentions outside "
            "the top of page 1 of a merchant statement. For these accounts, Applicable Fees, ETF, and Equipment Billing "
            "can still be eligible; only Accelerated Fees and Annual Fees are not billable due to Velocity. "
            "For Velocity statement-header accounts only, if the Velocity/MRF terms explicitly state an Early "
            "Termination Fee amount, such as 'Early Termination Fee of $XXX', use that amount for ETF even if "
            "the processor MPA ETF line is blank. "
            "MRF page 2 is required as legal cause to bill Applicable Fees, Accelerated Fees, and "
            "Equipment Billing. If page 2 of the MRF is missing, set mrf_page_2_present to false, "
            "set applicable_fees, accelerated_fees, and equipment_billing to 0, and add a clear "
            "question saying MRF page 2 is missing. If page 2 of the MRF is included, set "
            "mrf_page_2_present to true and extract the contract term in months from it. "
            "If page 2 is present but no contract term is supported by the documents, use 36 months as the default. "
            "Compute contract_end_date as MRF signed date plus contract_months and return it in MM/DD/YYYY format. "
            "Applicable Fees apply only if the account is closed before contract_end_date. When MRF page 2 is present, "
            "bill the exact four amounts on MRF page 1 directly underneath the Special Instruction box: "
            "Equipment Application, File Build Fee, Programming Fee, and Installation Fee. These become billable because of the MRF page 2 early-close "
            "language even if page 1 special instructions say the fees below are waived. Do not include ETF, "
            "equipment retail value, annual fees, lease amounts, monthly fees, statement fees, or reject fees in "
            "Applicable Fees. Copy the exact dollar amounts printed in those four boxes, preserving cents exactly. "
            "Return exactly four applicable_fee_details with fee_name exactly Equipment Application, File Build Fee, "
            "Programming Fee, and Installation Fee. If an amount is blank or unreadable, use 0 for that line and add "
            "a question instead of substituting a nearby amount. Pay special attention to Installation Fee: if the "
            "MRF prints it as a whole-dollar amount with no cents, return that whole-dollar amount exactly and do not "
            "convert it to an amount ending in .99. Sum only those four page 1 applicable-fee line items "
            "in applicable_fees. "
            "Equipment Billing should come only from the MRF equipment placement / equipment billing area. Use the "
            "equipment retail value as the equipment_billing amount and identify the equipment name and source in "
            "equipment_billing_detail. Do not use ETF, Early Termination Fee, ISO deploy, fee schedule, "
            "monthly payment, applicable fee, programming fee, installation fee, file build fee, or equipment "
            "application fee amounts as Equipment Billing. If the only visible equipment-related amount is tied "
            "to one of those fee labels instead of an MRF retail value / equipment placement field, set "
            "equipment_billing to 0 and add a question. "
            "Accelerated Fees equal the eligible recurring monthly fees multiplied by remaining_contract_months, "
            "where remaining_contract_months is the whole-month difference between the manually entered cancellation "
            "date and contract_end_date. Exclude ACH Reject fees, invalid TIN fees, PCI non-validation fees, "
            "PCI non-compliance fees, and other one-time, reject, chargeback, non-processing, compliance, "
            "tax/TIN, or pass-through fees from accelerated fees. Do not treat an annual PCI fee as a PCI "
            "non-validation/non-compliance fee for this exclusion; annual fees are handled separately. If the merchant never processed "
            "and the documents show a monthly minimum plus monthly statement fee, use those recurring monthly amounts "
            "as the monthly average. Otherwise, use up to the last 12 statements; if fewer than 12 statements are "
            "uploaded, average only the uploaded statement count and report that count as statement_count_used. "
            "For each statement, return accelerated_statement_details with fees_charged, ach_reject_fees, "
            "pci_non_validation_fees, and eligible_fees = fees_charged minus ach_reject_fees minus "
            "PCI non-validation/non-compliance fees. The app will recalculate accelerated_fees from "
            "those statement details and remaining_contract_months. "
            "Examine the MPA for up to two annual fees and the month each annual fee should be billed. For each annual "
            "fee, identify the billing month and fee amount. The app will recalculate repeat counts locally, but "
            "your count should include every matching annual billing month from the calendar year after cancellation "
            "through contract_end_date. Put those totals in annual_fee_1 and annual_fee_2. "
            "Do not extract or populate unpaid processing fees; that field is manually entered by the user. "
            "Equipment Billing covers any equipment-related "
            "cancellation, recovery, purchase, rental, or non-return charges supported by the documents. "
            "Lease amounts may be missing and manually entered later. Return 0 for unsupported amounts and "
            "put uncertainty in questions. "
            f"Account DBA: {account.dba}. Merchant ID: {account.merchant_id}. "
            f"Manually entered cancellation date: {format_date(account.cancellation_date) or 'not entered'}. "
            f"Current calculated contract end date, if available: {contract_end_date(account.mrf_signed_date, account.contract_months) or 'not available'}. "
            f"Current calculated remaining contract months, if available: "
            f"{remaining_contract_months(account.cancellation_date, contract_end_date(account.mrf_signed_date, account.contract_months))}."
        )

    def _upload_file(self, path):
        boundary = "----cancel-fee-" + uuid.uuid4().hex
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        fields = {"purpose": "user_data"}
        file_bytes = path.read_bytes()
        chunks = []
        for name, value in fields.items():
            chunks.append(f"--{boundary}\r\n".encode())
            chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode()
        )
        chunks.append(file_bytes)
        chunks.append(f"\r\n--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        req = urllib.request.Request(
            OPENAI_API_BASE + "/files",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))["id"]

    def _json_request(self, method, path, body):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            OPENAI_API_BASE + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"OpenAI request failed: {exc.code} {detail}") from exc

    def _extract_text(self, response):
        if response.get("output_text"):
            return response["output_text"]
        pieces = []
        for item in response.get("output", []):
            for content in item.get("content", []):
                if content.get("type") in {"output_text", "text"}:
                    pieces.append(content.get("text", ""))
        return "\n".join(pieces).strip()


class SettingsDialog(Toplevel):
    def __init__(self, master, settings, on_save):
        super().__init__(master)
        self.title("Settings")
        self.resizable(False, False)
        self.on_save = on_save
        self.api_key = StringVar(value=settings.get("api_key", ""))
        self.model = StringVar(value=settings.get("model", "gpt-4.1-mini"))
        self.account_root = StringVar(value=settings.get("account_root", str(DEFAULT_ACCOUNT_ROOT)))

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=BOTH, expand=True)
        ttk.Label(frame, text="OpenAI API Key").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.api_key, width=58, show="*").grid(row=1, column=0, sticky="ew", pady=(2, 10))
        ttk.Label(frame, text="Model").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.model, width=30).grid(row=3, column=0, sticky="w", pady=(2, 12))
        ttk.Label(frame, text="Account Folder Path").grid(row=4, column=0, sticky="w")
        folder_row = ttk.Frame(frame)
        folder_row.grid(row=5, column=0, sticky="ew", pady=(2, 12))
        folder_row.columnconfigure(0, weight=1)
        ttk.Entry(folder_row, textvariable=self.account_root, width=58).grid(row=0, column=0, sticky="ew")
        ttk.Button(folder_row, text="Browse", command=self.browse_folder).grid(row=0, column=1, padx=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=LEFT, padx=(0, 8))
        ttk.Button(buttons, text="Save", command=self.save).pack(side=LEFT)
        self.transient(master)
        self.grab_set()

    def browse_folder(self):
        folder = filedialog.askdirectory(title="Select account folder path", initialdir=self.account_root.get() or str(DEFAULT_ACCOUNT_ROOT))
        if folder:
            self.account_root.set(folder)

    def save(self):
        self.on_save({
            "api_key": self.api_key.get().strip(),
            "model": self.model.get().strip(),
            "account_root": self.account_root.get().strip() or str(DEFAULT_ACCOUNT_ROOT),
        })
        self.destroy()


class AccountDialog(Toplevel):
    def __init__(self, master, account=None, on_save=None):
        super().__init__(master)
        self.title("Account")
        self.resizable(False, False)
        self.on_save = on_save
        self.account = account
        self.dba = StringVar(value=account.dba if account else "")
        self.merchant_id = StringVar(value=account.merchant_id if account else "")

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=BOTH, expand=True)
        ttk.Label(frame, text="DBA").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.dba, width=44).grid(row=1, column=0, sticky="ew", pady=(2, 10))
        ttk.Label(frame, text="Merchant ID").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.merchant_id, width=30).grid(row=3, column=0, sticky="w", pady=(2, 12))
        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=LEFT, padx=(0, 8))
        ttk.Button(buttons, text="Save", command=self.save).pack(side=LEFT)
        self.transient(master)
        self.grab_set()

    def save(self):
        dba = self.dba.get().strip()
        merchant_id = self.merchant_id.get().strip()
        if not dba or not merchant_id:
            messagebox.showwarning("Missing information", "Enter both a DBA and merchant ID.")
            return
        if self.account:
            self.account.dba = dba
            self.account.merchant_id = merchant_id
            self.account.folder_name = account_folder_name(dba, merchant_id)
        else:
            self.account = Account(
                id=uuid.uuid4().hex,
                dba=dba,
                merchant_id=merchant_id,
                folder_name=account_folder_name(dba, merchant_id),
            )
        self.on_save(self.account)
        self.destroy()


class NotesDialog(Toplevel):
    def __init__(self, master, account, on_save):
        super().__init__(master)
        self.title("Analysis Notes and Questions")
        self.geometry("760x520")
        self.minsize(520, 360)
        self.configure(bg=COLORS["bg"])
        self.account = account
        self.on_save = on_save

        frame = ttk.Frame(self, padding=14, style="App.TFrame")
        frame.pack(fill=BOTH, expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.text = Text(frame, wrap="word", bg="#ffffff", fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat", padx=12, pady=12, font=("Segoe UI", 10))
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text.insert(END, account.notes or "")
        buttons = ttk.Frame(frame, style="App.TFrame")
        buttons.grid(row=1, column=0, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=LEFT, padx=(0, 8))
        ttk.Button(buttons, text="Save", command=self.save, style="Accent.TButton").pack(side=LEFT)
        self.transient(master)
        self.grab_set()

    def save(self):
        self.account.notes = self.text.get("1.0", END).strip()
        self.on_save()
        self.destroy()


class DocumentsDialog(Toplevel):
    def __init__(self, master, account, documents, on_open_folder):
        super().__init__(master)
        self.title("Documents")
        self.geometry("820x420")
        self.minsize(560, 320)
        self.configure(bg=COLORS["bg"])

        frame = ttk.Frame(self, padding=14, style="App.TFrame")
        frame.pack(fill=BOTH, expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        docs_list = ttk.Treeview(frame, columns=("type", "modified"), show="tree headings")
        docs_list.heading("#0", text="File")
        docs_list.heading("type", text="Type")
        docs_list.heading("modified", text="Modified")
        docs_list.column("#0", width=520)
        docs_list.column("type", width=130)
        docs_list.column("modified", width=150)
        docs_list.grid(row=0, column=0, sticky="nsew")
        for doc in documents:
            docs_list.insert("", END, text=doc.get("name", ""), values=(doc.get("kind", ""), doc.get("modified", "")))
        buttons = ttk.Frame(frame, style="App.TFrame")
        buttons.grid(row=1, column=0, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Open Account Folder", command=on_open_folder).pack(side=LEFT, padx=(0, 8))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side=LEFT)
        self.transient(master)
        self.grab_set()


class BillingAttemptsDialog(Toplevel):
    def __init__(self, master, account, on_save):
        super().__init__(master)
        self.title("Billing Attempts")
        self.geometry("680x420")
        self.minsize(540, 340)
        self.configure(bg=COLORS["bg"])
        self.account = account
        self.on_save = on_save
        self.amount_var = StringVar(value="")
        self.date_var = StringVar(value=datetime.now().strftime("%m/%d/%Y"))
        self.status_var = StringVar(value="Pending")

        frame = ttk.Frame(self, padding=14, style="App.TFrame")
        frame.pack(fill=BOTH, expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        self.attempts_list = ttk.Treeview(frame, columns=("amount", "date", "status"), show="headings")
        self.attempts_list.heading("amount", text="Amount Billed")
        self.attempts_list.heading("date", text="Date")
        self.attempts_list.heading("status", text="Status")
        self.attempts_list.column("amount", width=130, anchor="e")
        self.attempts_list.column("date", width=130)
        self.attempts_list.column("status", width=120)
        self.attempts_list.grid(row=0, column=0, sticky="nsew")
        self.attempts_list.bind("<<TreeviewSelect>>", self.on_attempt_select)

        editor = ttk.Frame(frame, style="App.TFrame")
        editor.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        ttk.Label(editor, text="Amount", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.amount_var, width=16).grid(row=1, column=0, sticky="ew", padx=(0, 10))
        ttk.Label(editor, text="Date", style="Muted.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Entry(editor, textvariable=self.date_var, width=16).grid(row=1, column=1, sticky="ew", padx=(0, 10))
        ttk.Label(editor, text="Status", style="Muted.TLabel").grid(row=0, column=2, sticky="w")
        ttk.Combobox(editor, textvariable=self.status_var, values=ATTEMPT_STATUSES, state="readonly", width=14).grid(row=1, column=2, sticky="ew", padx=(0, 10))
        ttk.Button(editor, text="Add", command=self.add_attempt, style="Accent.TButton").grid(row=1, column=3, padx=(0, 8))
        ttk.Button(editor, text="Update Selected", command=self.update_selected).grid(row=1, column=4, padx=(0, 8))
        ttk.Button(editor, text="Delete Selected", command=self.delete_selected).grid(row=1, column=5)

        buttons = ttk.Frame(frame, style="App.TFrame")
        buttons.grid(row=2, column=0, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Close", command=self.close).pack(side=LEFT)

        self.refresh()
        self.transient(master)
        self.grab_set()

    def refresh(self):
        self.attempts_list.delete(*self.attempts_list.get_children())
        for idx, item in enumerate(self.account.billing_attempts):
            amount = f"${to_money(item.get('amount', 0)):,.2f}"
            self.attempts_list.insert(
                "",
                END,
                iid=str(idx),
                values=(amount, item.get("date", ""), normalize_attempt_status(item.get("status"))),
            )

    def on_attempt_select(self, _event=None):
        selection = self.attempts_list.selection()
        if not selection:
            return
        idx = int(selection[0])
        if not 0 <= idx < len(self.account.billing_attempts):
            return
        item = self.account.billing_attempts[idx]
        self.amount_var.set(money(item.get("amount", 0)))
        self.date_var.set(format_date(item.get("date", "")))
        self.status_var.set(normalize_attempt_status(item.get("status")))

    def add_attempt(self):
        amount = money(self.amount_var.get())
        if to_money(amount) <= 0:
            messagebox.showwarning("Amount needed", "Enter an amount greater than 0.")
            return
        date_text = format_date(self.date_var.get())
        if self.date_var.get().strip() and not parse_date(self.date_var.get()):
            messagebox.showwarning("Invalid date", "Enter the date as MM/DD/YYYY.")
            return
        self.account.billing_attempts.append({"amount": amount, "date": date_text, "status": normalize_attempt_status(self.status_var.get())})
        self.amount_var.set("")
        self.date_var.set(datetime.now().strftime("%m/%d/%Y"))
        self.status_var.set("Pending")
        self.refresh()
        self.on_save()

    def update_selected(self):
        selection = self.attempts_list.selection()
        if not selection:
            messagebox.showinfo("Select an attempt", "Select a billing attempt to update.")
            return
        idx = int(selection[0])
        if not 0 <= idx < len(self.account.billing_attempts):
            return
        amount = money(self.amount_var.get())
        if to_money(amount) <= 0:
            messagebox.showwarning("Amount needed", "Enter an amount greater than 0.")
            return
        date_text = format_date(self.date_var.get())
        if self.date_var.get().strip() and not parse_date(self.date_var.get()):
            messagebox.showwarning("Invalid date", "Enter the date as MM/DD/YYYY.")
            return
        self.account.billing_attempts[idx] = {
            "amount": amount,
            "date": date_text,
            "status": normalize_attempt_status(self.status_var.get()),
        }
        self.refresh()
        self.attempts_list.selection_set(str(idx))
        self.on_save()

    def delete_selected(self):
        selection = self.attempts_list.selection()
        if not selection:
            return
        for iid in sorted((int(item) for item in selection), reverse=True):
            if 0 <= iid < len(self.account.billing_attempts):
                del self.account.billing_attempts[iid]
        self.refresh()
        self.on_save()

    def close(self):
        self.on_save()
        self.destroy()


class App(Tk):
    def __init__(self):
        global ACCOUNT_ROOT
        super().__init__()
        self.title("Cancellation Fee Calculator")
        self.geometry("1380x820")
        self.minsize(1180, 700)
        self.configure(bg=COLORS["bg"])
        self.settings = read_json(SETTINGS_FILE, {"model": "gpt-4.1-mini", "api_key": "", "account_root": str(DEFAULT_ACCOUNT_ROOT)})
        self.settings.setdefault("model", "gpt-4.1-mini")
        self.settings.setdefault("api_key", "")
        self.settings.setdefault("account_root", str(DEFAULT_ACCOUNT_ROOT))
        ACCOUNT_ROOT = Path(self.settings.get("account_root") or str(DEFAULT_ACCOUNT_ROOT)).expanduser()
        ACCOUNT_ROOT.mkdir(parents=True, exist_ok=True)
        self.migrate_legacy_desktop_folder()
        self.accounts = [account_from_dict(item) for item in read_json(DATA_FILE, [])]
        self.selected_id = None
        self.vars = {}
        self.applicable_vars = {}
        self.entries = {}
        self.status = StringVar(value="Ready")
        self._configure_styles()
        self._build_ui()
        self.sync_accounts_from_folders()
        self.refresh_accounts()

    def migrate_legacy_desktop_folder(self):
        legacy_root = Path(os.environ.get("USERPROFILE", Path.home())) / "Desktop" / "Cancel Fees"
        if legacy_root == ACCOUNT_ROOT or not legacy_root.exists():
            return
        for legacy_item in legacy_root.iterdir():
            target = ACCOUNT_ROOT / legacy_item.name
            if target.exists():
                continue
            legacy_item.rename(target)

    def _configure_styles(self):
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass
        default_font = ("Segoe UI", 10)
        label_font = ("Segoe UI", 9)
        heading_font = ("Segoe UI", 11, "bold")
        title_font = ("Segoe UI", 15, "bold")
        total_font = ("Segoe UI", 17, "bold")

        self.style.configure(".", font=default_font, background=COLORS["bg"], foreground=COLORS["text"])
        self.style.configure("App.TFrame", background=COLORS["bg"])
        self.style.configure("Sidebar.TFrame", background=COLORS["sidebar"])
        self.style.configure("Panel.TFrame", background=COLORS["panel"])
        self.style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=label_font)
        self.style.configure("Sidebar.TLabel", background=COLORS["sidebar"], foreground=COLORS["text"], font=label_font)
        self.style.configure("Panel.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=label_font)
        self.style.configure("Title.TLabel", background=COLORS["sidebar"], foreground=COLORS["text"], font=title_font)
        self.style.configure("PanelTitle.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=heading_font)
        self.style.configure("Muted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=label_font)
        self.style.configure("Total.TLabel", background=COLORS["panel"], foreground=COLORS["accent_dark"], font=total_font)
        self.style.configure("TotalCaption.TLabel", background=COLORS["panel"], foreground=COLORS["muted"], font=("Segoe UI", 9, "bold"))

        self.style.configure("TLabelframe", background=COLORS["panel"], bordercolor=COLORS["border"], relief="solid", borderwidth=1)
        self.style.configure("TLabelframe.Label", background=COLORS["panel"], foreground=COLORS["text"], font=heading_font)
        self.style.configure("TEntry", fieldbackground=COLORS["field"], bordercolor=COLORS["border"], lightcolor=COLORS["border"], darkcolor=COLORS["border"], padding=6)
        self.style.configure("TCombobox", fieldbackground=COLORS["field"], bordercolor=COLORS["border"], padding=5)
        self.style.configure("TCheckbutton", background=COLORS["panel"], foreground=COLORS["text"])

        self.style.configure("TButton", background="#e8eef7", foreground=COLORS["text"], bordercolor="#cbd5e1", padding=(12, 7), focusthickness=0)
        self.style.map("TButton", background=[("active", "#dbeafe")], bordercolor=[("active", COLORS["accent"])])
        self.style.configure("Accent.TButton", background=COLORS["accent"], foreground="#ffffff", bordercolor=COLORS["accent"], padding=(14, 8))
        self.style.map("Accent.TButton", background=[("active", COLORS["accent_dark"])], foreground=[("active", "#ffffff")])

        self.style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff", foreground=COLORS["text"], bordercolor=COLORS["border"], rowheight=31, font=("Segoe UI", 9))
        self.style.configure("Treeview.Heading", background="#e8eef7", foreground=COLORS["muted"], relief="flat", font=("Segoe UI", 9, "bold"))
        self.style.map("Treeview", background=[("selected", COLORS["accent"])], foreground=[("selected", "#ffffff")])

    def _build_ui(self):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        left = ttk.Frame(self, padding=14, style="Sidebar.TFrame")
        left.grid(row=0, column=0, sticky="nsew")
        left.rowconfigure(2, weight=1)
        left.columnconfigure(0, weight=1)

        ttk.Label(left, text="Accounts", style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 12))
        filter_row = ttk.Frame(left, style="Sidebar.TFrame")
        filter_row.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(filter_row, text="Billing Status", style="Sidebar.TLabel").pack(side=LEFT)
        self.status_filter_var = StringVar(value="All")
        status_filter = ttk.Combobox(filter_row, textvariable=self.status_filter_var, values=["All"] + STATUSES, state="readonly", width=18)
        status_filter.pack(side=LEFT, padx=(8, 0))
        status_filter.bind("<<ComboboxSelected>>", lambda _event: self.refresh_accounts())
        self.account_list = ttk.Treeview(left, columns=("merchant_id", "status", "total"), show="tree headings", height=26)
        self.account_list.heading("#0", text="DBA")
        self.account_list.heading("merchant_id", text="Merchant ID")
        self.account_list.heading("status", text="Status")
        self.account_list.heading("total", text="Net Due")
        self.account_list.column("#0", width=260)
        self.account_list.column("merchant_id", width=130)
        self.account_list.column("status", width=110)
        self.account_list.column("total", width=105, anchor="e")
        self.account_list.grid(row=2, column=0, sticky="nsew")
        self.account_list.tag_configure("paid", background="#dcfce7", foreground="#14532d")
        self.account_list.tag_configure("pending_review", background="#fef3c7", foreground="#713f12")
        self.account_list.tag_configure("rejected", background="#fee2e2", foreground="#7f1d1d")
        self.account_list.bind("<<TreeviewSelect>>", self.on_account_select)

        left_buttons = ttk.Frame(left, style="Sidebar.TFrame")
        left_buttons.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        ttk.Button(left_buttons, text="Add", command=self.add_account).pack(side=LEFT)
        ttk.Button(left_buttons, text="Edit", command=self.edit_account).pack(side=LEFT, padx=6)
        ttk.Button(left_buttons, text="Delete", command=self.delete_account).pack(side=LEFT)
        ttk.Button(left_buttons, text="Refresh", command=self.refresh_from_folder).pack(side=LEFT, padx=(6, 0))

        right = ttk.Frame(self, padding=(14, 14, 14, 14), style="App.TFrame")
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(4, weight=1)

        toolbar = ttk.Frame(right, style="App.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ttk.Button(toolbar, text="Open Account Folder", command=self.open_account_folder).pack(side=LEFT)
        ttk.Button(toolbar, text="Analyze with OpenAI", command=self.analyze_documents, style="Accent.TButton").pack(side=LEFT, padx=8)
        ttk.Button(toolbar, text="Settings", command=self.open_settings).pack(side=RIGHT)

        info = ttk.LabelFrame(right, text="Account Details", padding=10)
        info.grid(row=1, column=0, sticky="ew")
        for idx in range(4):
            info.columnconfigure(idx, weight=1)
        self._add_field(info, "mrf_signed_date", "MRF Signed Date", 0, 0)
        self._add_field(info, "cancellation_date", "Cancellation Date", 0, 1)
        self._add_field(info, "contract_months", "Contract Months", 0, 2)
        self._add_field(info, "contract_end_date", "Contract End Date", 1, 2, readonly=True)
        self._add_field(info, "remaining_contract_months", "Remaining Contract Months", 1, 1, readonly=True)
        self.status_var = StringVar(value="In Progress")
        self.reject_code_var = StringVar(value="")
        status_frame = ttk.Frame(info, style="Panel.TFrame")
        status_frame.grid(row=0, column=3, sticky="ew", padx=(0, 14), pady=(0, 8))
        ttk.Label(status_frame, text="Billing Status", style="Panel.TLabel").pack(anchor="w")
        status_combo = ttk.Combobox(status_frame, textvariable=self.status_var, values=STATUSES, state="readonly", width=22)
        status_combo.pack(fill=X)
        status_combo.bind("<<ComboboxSelected>>", self.on_status_changed)
        reject_frame = ttk.Frame(info, style="Panel.TFrame")
        reject_frame.grid(row=2, column=3, sticky="ew", padx=(0, 14), pady=(0, 8))
        ttk.Label(reject_frame, text="Reject Code", style="Panel.TLabel").pack(anchor="w")
        ttk.Entry(reject_frame, textvariable=self.reject_code_var, width=24).pack(fill=X)

        fees = ttk.LabelFrame(right, text="Editable Cancellation Fees", padding=10)
        fees.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        for idx, (key, label) in enumerate(FEE_FIELDS):
            self._add_field(fees, key, label, idx // 3, idx % 3, fee=True)
        self.equipment_returned_var = StringVar(value="0")
        ttk.Checkbutton(
            fees,
            text="Equipment Returned",
            variable=self.equipment_returned_var,
            onvalue="1",
            offvalue="0",
            command=self.on_equipment_returned_changed,
        ).grid(row=1, column=2, sticky="w", pady=(0, 8))
        self.total_var = StringVar(value="$0.00")
        paid_frame = ttk.Frame(fees, style="Panel.TFrame")
        paid_frame.grid(row=6, column=1, sticky="ew", padx=(0, 14), pady=(12, 0))
        ttk.Label(paid_frame, text="Billing Attempts", style="Panel.TLabel").pack(anchor="w")
        ttk.Button(paid_frame, text="Manage Attempts", command=self.open_billing_attempts).pack(fill=X)
        ttk.Label(fees, text="Net Due", style="TotalCaption.TLabel").grid(row=6, column=2, sticky="w", pady=(12, 0))
        ttk.Label(fees, textvariable=self.total_var, style="Total.TLabel").grid(row=7, column=2, sticky="w")

        applicable_lines = ttk.LabelFrame(right, text="Applicable Fee Line Items", padding=10)
        applicable_lines.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        for idx, (key, label) in enumerate(APPLICABLE_LINE_FIELDS):
            self._add_applicable_line_field(applicable_lines, key, label, idx // 4, idx % 4)

        bottom = ttk.Frame(right, style="App.TFrame")
        bottom.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(bottom, textvariable=self.status, style="Muted.TLabel").pack(side=LEFT)
        ttk.Button(bottom, text="Analysis Notes", command=self.open_notes).pack(side=RIGHT, padx=(8, 0))
        ttk.Button(bottom, text="Documents", command=self.open_documents).pack(side=RIGHT, padx=(8, 0))
        ttk.Button(bottom, text="Save Changes", command=self.save_current, style="Accent.TButton").pack(side=RIGHT)

    def _add_field(self, parent, key, label, row, col, fee=False, readonly=False):
        outer = ttk.Frame(parent, style="Panel.TFrame")
        outer.grid(row=row * 2, column=col, sticky="ew", padx=(0, 14), pady=(0, 8))
        ttk.Label(outer, text=label, style="Panel.TLabel").pack(anchor="w")
        var = StringVar(value="")
        entry = ttk.Entry(outer, textvariable=var, width=24)
        if readonly:
            entry.configure(state="readonly")
        entry.pack(fill=X)
        var.trace_add("write", lambda *_: self.update_total())
        if key in {"mrf_signed_date", "contract_months", "cancellation_date"}:
            var.trace_add("write", lambda *_: self.update_contract_dates())
        self.vars[key] = (var, fee)
        self.entries[key] = entry

    def _add_applicable_line_field(self, parent, key, label, row, col):
        outer = ttk.Frame(parent, style="Panel.TFrame")
        outer.grid(row=row, column=col, sticky="ew", padx=(0, 14), pady=(0, 8))
        ttk.Label(outer, text=label, style="Panel.TLabel").pack(anchor="w")
        var = StringVar(value="0.00")
        entry = ttk.Entry(outer, textvariable=var, width=22)
        entry.pack(fill=X)
        var.trace_add("write", lambda *_: self.update_applicable_total_from_lines())
        self.applicable_vars[key] = var

    def set_entry_value(self, key, value):
        var, _fee = self.vars[key]
        entry = self.entries.get(key)
        old_state = entry.cget("state") if entry is not None else "normal"
        if entry is not None and old_state == "readonly":
            entry.configure(state="normal")
        var.set(value)
        if entry is not None and old_state == "readonly":
            entry.configure(state="readonly")

    def refresh_accounts(self):
        self.account_list.delete(*self.account_list.get_children())
        status_filter = self.status_filter_var.get() if hasattr(self, "status_filter_var") else "All"
        visible_accounts = [
            account for account in self.accounts
            if status_filter == "All" or account.status == status_filter
        ]
        if status_filter == "All":
            visible_accounts.sort(key=lambda account: (account.net_due() <= 0, account.dba.lower()))
        else:
            visible_accounts.sort(key=lambda account: account.dba.lower())
        for account in visible_accounts:
            tags = ()
            if account.status == "Rejected":
                tags = ("rejected",)
            elif account.net_due() <= 0:
                tags = ("paid",)
            elif account.has_stale_pending_billing():
                tags = ("pending_review",)
            self.account_list.insert(
                "",
                END,
                iid=account.id,
                text=account.dba,
                values=(account.merchant_id, account.status, f"${account.net_due():,.2f}"),
                tags=tags,
            )
        if self.selected_id and self.selected_id in [a.id for a in visible_accounts]:
            self.account_list.selection_set(self.selected_id)
        elif visible_accounts:
            self.selected_id = visible_accounts[0].id
            self.account_list.selection_set(visible_accounts[0].id)
        else:
            self.selected_id = None
            self.clear_form()

    def sync_accounts_from_folders(self):
        ACCOUNT_ROOT.mkdir(parents=True, exist_ok=True)
        existing = {account.folder_name.lower(): account for account in self.accounts if account.folder_name}
        changed = False
        for folder in ACCOUNT_ROOT.iterdir():
            if not folder.is_dir():
                continue
            if folder.name.lower() in existing:
                continue
            dba, merchant_id = parse_account_folder_name(folder.name)
            if not merchant_id:
                continue
            self.accounts.append(
                Account(
                    id=uuid.uuid4().hex,
                    dba=dba,
                    merchant_id=merchant_id,
                    folder_name=folder.name,
                )
            )
            changed = True
        if changed:
            self.persist()

    def refresh_from_folder(self):
        before = len(self.accounts)
        self.sync_accounts_from_folders()
        self.refresh_accounts()
        added = len(self.accounts) - before
        self.status.set(f"Synced {ACCOUNT_ROOT}. Added {added} account(s).")

    def selected_account(self):
        if not self.selected_id:
            return None
        return next((a for a in self.accounts if a.id == self.selected_id), None)

    def on_account_select(self, _event=None):
        selection = self.account_list.selection()
        if not selection:
            return
        self.selected_id = selection[0]
        self.load_account(self.selected_account())

    def load_account(self, account):
        if not account:
            self.clear_form()
            return
        for key, (var, fee) in self.vars.items():
            if fee:
                var.set(money(account.fees.get(key, "0")))
            elif key in {"mrf_signed_date", "cancellation_date", "contract_end_date"}:
                var.set(format_date(getattr(account, key, "")))
            else:
                var.set(str(getattr(account, key, "")))
        self.update_contract_dates()
        for key, var in self.applicable_vars.items():
            var.set(money(account.applicable_line_items.get(key, "0")))
        self.update_applicable_total_from_lines()
        self.equipment_returned_var.set("1" if account.equipment_returned else "0")
        self.apply_equipment_returned_state()
        self.status_var.set(account.status)
        self.reject_code_var.set(account.reject_code)
        account.documents = self.scan_documents(account)
        self.update_total()

    def clear_form(self):
        for var, _fee in self.vars.values():
            var.set("")
        for var in self.applicable_vars.values():
            var.set("0.00")
        self.equipment_returned_var.set("0")
        self.apply_equipment_returned_state()
        self.status_var.set("In Progress")
        self.reject_code_var.set("")
        self.total_var.set("$0.00")

    def add_account(self):
        AccountDialog(self, on_save=self.save_new_account)

    def save_new_account(self, account):
        account.folder_path.mkdir(parents=True, exist_ok=True)
        self.accounts.append(account)
        self.selected_id = account.id
        self.persist()
        self.refresh_accounts()

    def edit_account(self):
        account = self.selected_account()
        if not account:
            return
        old_path = account.folder_path
        old_values = (account.dba, account.merchant_id, account.folder_name)
        AccountDialog(self, account=account, on_save=lambda _account: self.save_edited_account(_account, old_path, old_values))

    def save_edited_account(self, account, old_path, old_values):
        new_path = account.folder_path
        if old_path.exists() and old_path != new_path:
            if new_path.exists():
                messagebox.showwarning("Folder exists", f"The folder already exists:\n{new_path}")
                account.dba, account.merchant_id, account.folder_name = old_values
                self.load_account(account)
                return
            else:
                old_path.rename(new_path)
        else:
            new_path.mkdir(parents=True, exist_ok=True)
        self.persist()
        self.refresh_accounts()

    def delete_account(self):
        account = self.selected_account()
        if not account:
            return
        if not messagebox.askyesno("Delete account", f"Delete {account.dba}?"):
            return
        self.accounts = [a for a in self.accounts if a.id != account.id]
        self.selected_id = None
        self.persist()
        self.refresh_accounts()

    def open_account_folder(self):
        account = self.selected_account()
        if not account:
            messagebox.showinfo("Select an account", "Add or select an account first.")
            return
        account.folder_path.mkdir(parents=True, exist_ok=True)
        os.startfile(account.folder_path)
        self.status.set(f"Opened {account.folder_path}.")

    def scan_documents(self, account):
        folder = account.folder_path
        if not folder.exists():
            return []
        documents = []
        for path in sorted(folder.iterdir(), key=lambda item: item.name.lower()):
            if not path.is_file() or path.suffix.lower() not in DOCUMENT_EXTENSIONS:
                continue
            documents.append(
                {
                    "path": str(path),
                    "name": path.name,
                    "kind": self.guess_document_kind(path.name),
                    "modified": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                }
            )
        return documents

    def guess_document_kind(self, name):
        lowered = name.lower()
        if "residual" in lowered:
            return "Residual Report"
        if "statement" in lowered or "merchant" in lowered:
            return "Merchant Statement"
        if "mrf" in lowered:
            return "MRF"
        if "application" in lowered or "app" in lowered:
            return "Application"
        if "lease" in lowered:
            return "Lease"
        return "Other"

    def velocity_statement_header_present(self, account):
        statement_docs = [
            doc for doc in self.scan_documents(account)
            if doc.get("kind") == "Merchant Statement" and Path(doc.get("path", "")).suffix.lower() == ".pdf"
        ]
        if not statement_docs or PdfReader is None:
            return None
        for doc in statement_docs:
            header_text = self.first_page_header_text(Path(doc["path"]))
            if header_text and "velocity business solutions" in header_text.lower():
                return True
        return False

    def first_page_header_text(self, path):
        try:
            reader = PdfReader(str(path))
            if not reader.pages:
                return ""
            text = reader.pages[0].extract_text() or ""
        except Exception:
            return ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "\n".join(lines[:12])

    def analyze_documents(self):
        account = self.selected_account()
        if not account:
            messagebox.showinfo("Select an account", "Add or select an account first.")
            return
        self.save_current(silent=True)
        if not parse_date(account.cancellation_date):
            messagebox.showinfo("Cancellation date needed", "Enter the cancellation date as MM/DD/YYYY before running analysis.")
            return
        account.documents = self.scan_documents(account)
        paths = [doc["path"] for doc in account.documents if Path(doc["path"]).exists()]
        if not paths:
            messagebox.showinfo("No documents", f"Add documents to this account folder first:\n{account.folder_path}")
            return
        self.status.set("Analyzing documents with OpenAI...")
        threading.Thread(target=self._analyze_worker, args=(account.id, paths), daemon=True).start()

    def _analyze_worker(self, account_id, paths):
        try:
            account = next(a for a in self.accounts if a.id == account_id)
            api_key = os.environ.get("OPENAI_API_KEY", "") or self.settings.get("api_key", "")
            analyzer = OpenAIAnalyzer(api_key, self.settings.get("model", "gpt-4.1-mini"))
            result = analyzer.analyze(account, paths)
            self.after(0, lambda: self.apply_analysis(account_id, result))
        except Exception as exc:
            detail = f"{exc}\n\n{traceback.format_exc()}"
            self.after(0, lambda: self.analysis_failed(detail))

    def apply_analysis(self, account_id, result):
        account = next((a for a in self.accounts if a.id == account_id), None)
        if not account:
            return
        verified_velocity_header = self.velocity_statement_header_present(account)
        if verified_velocity_header is not None:
            result["velocity_statement_header_present"] = verified_velocity_header
            result["velocity_statement_header_verified_locally"] = True
        manual_only_fee_fields = {"unpaid_processing_fees"}
        for key, _label in FEE_FIELDS:
            if key in manual_only_fee_fields:
                continue
            if key in result:
                account.fees[key] = money(result[key])
        if not result.get("mrf_page_2_present"):
            account.fees["applicable_fees"] = "0.00"
            account.fees["accelerated_fees"] = "0.00"
            account.fees["equipment_billing"] = "0.00"
        if result.get("velocity_statement_header_present"):
            account.fees["accelerated_fees"] = "0.00"
            account.fees["annual_fee_1"] = "0.00"
            account.fees["annual_fee_2"] = "0.00"
            result["accelerated_fees"] = 0
            result["annual_fee_1"] = 0
            result["annual_fee_2"] = 0
            result["accelerated_statement_details"] = []
            velocity_etf = velocity_etf_from_result_text(result) or velocity_etf_from_account_documents(account)
            if velocity_etf:
                account.fees["early_termination_fee"] = money(velocity_etf)
                result["early_termination_fee"] = velocity_etf
                result["early_termination_fee_source"] = "Velocity/MRF terms evidence"
        if account.equipment_returned:
            account.fees["equipment_billing"] = "0.00"
        elif not equipment_billing_is_supported(result):
            account.fees["equipment_billing"] = "0.00"
            result["equipment_billing"] = 0
            result["equipment_billing_detail"] = {
                "equipment": "",
                "retail_value": 0,
                "source": "Equipment billing zeroed: extracted amount looked like ETF, ISO deploy, or fee-schedule evidence instead of MRF equipment placement retail value.",
            }
            result.setdefault("questions", []).append(
                "Equipment billing was zeroed because the extracted amount did not clearly come from an MRF equipment placement retail value."
            )
        for key in ["mrf_signed_date"]:
            if result.get(key):
                setattr(account, key, format_date(result[key]))
        if result.get("contract_months"):
            account.contract_months = str(result["contract_months"])
        if result.get("velocity_statement_header_present"):
            account.contract_months = "36"
        else:
            evidence_contract_months = contract_months_from_result(result)
            if evidence_contract_months:
                account.contract_months = str(evidence_contract_months)
                result["contract_months"] = evidence_contract_months
        account.contract_end_date = contract_end_date(account.mrf_signed_date, account.contract_months)
        if not account.contract_end_date and result.get("contract_end_date"):
            account.contract_end_date = format_date(result["contract_end_date"])
        account.remaining_contract_months = str(remaining_contract_months(account.cancellation_date, account.contract_end_date))
        result["remaining_contract_months"] = to_money(account.remaining_contract_months)
        if result.get("mrf_page_2_present"):
            self.recalculate_applicable_fees(account, result)
        if result.get("mrf_page_2_present") and not result.get("velocity_statement_header_present"):
            self.recalculate_accelerated_fees(account, result)
        if not result.get("velocity_statement_header_present"):
            self.recalculate_annual_fees(account, result)
        account.extracted = result
        evidence = "\n".join(
            f"- {item.get('field', '')}: {item.get('detail', '')} ({item.get('source', '')})"
            for item in result.get("evidence", [])
        )
        applicable_fees = "\n".join(
            "- {name}: ${amount:,.2f} ({source})".format(
                name=item.get("fee_name", "Applicable fee"),
                amount=to_money(item.get("amount", 0)),
                source=item.get("source", ""),
            )
            for item in result.get("applicable_fee_details", [])
        )
        etf_note = f"${to_money(result.get('early_termination_fee', account.fees.get('early_termination_fee', 0))):,.2f}"
        if result.get("early_termination_fee_source"):
            etf_note += f" ({result.get('early_termination_fee_source')})"
        equipment_detail = result.get("equipment_billing_detail", {})
        equipment_note = "No equipment billing returned."
        if equipment_detail:
            equipment_note = "{equipment}: ${value:,.2f} retail value ({source})".format(
                equipment=equipment_detail.get("equipment", "Equipment"),
                value=to_money(equipment_detail.get("retail_value", 0)),
                source=equipment_detail.get("source", ""),
            )
        accelerated_detail = result.get("accelerated_fee_detail", {})
        accelerated_note = "No accelerated fee detail returned."
        if accelerated_detail:
            excluded = ", ".join(accelerated_detail.get("excluded_fees", [])) or "None"
            accelerated_note = (
                f"{accelerated_detail.get('calculation', '')}\n"
                f"Monthly average: ${to_money(accelerated_detail.get('monthly_average', 0)):,.2f}; "
                f"Remaining months: {to_money(accelerated_detail.get('remaining_months', 0)):g}; "
                f"Excluded fees: {excluded}; Source: {accelerated_detail.get('source', '')}"
            )
        annual_fees = "\n".join(
            "- {name}: ${amount:,.2f} in {month} x {count:g} remaining = ${total:,.2f} ({source})".format(
                name=item.get("fee_name", "Annual fee"),
                amount=to_money(item.get("fee_amount", 0)),
                month=item.get("billing_month", ""),
                count=to_money(item.get("remaining_billings", 0)),
                total=to_money(item.get("total", 0)),
                source=item.get("source", ""),
            )
            for item in result.get("annual_fee_details", [])
        )
        questions = "\n".join(f"- {q}" for q in result.get("questions", []))
        page_2_note = ""
        if not result.get("mrf_page_2_present"):
            page_2_note = "MRF page 2 missing: do not bill Applicable Fees, Accelerated Fees, or Equipment Billing.\n\n"
        velocity_note = ""
        if result.get("velocity_statement_header_present"):
            velocity_note = "Velocity Business Solutions header detected at the top of page 1 of a merchant statement: Accelerated Fees and Annual Fees are not billable, but Applicables, ETF, and Equipment Billing can still be eligible.\n\n"
            velocity_note += "Velocity statement header term rule applied: contract term set to 36 months regardless of MRF term.\n\n"
        elif result.get("velocity_statement_header_verified_locally"):
            velocity_note = "Local statement-header check did not find Velocity Business Solutions at the top of page 1, so Velocity zero-out rules were not applied.\n\n"
        account.notes = (
            page_2_note
            + velocity_note
            + f"Confidence: {result.get('confidence', '')}\n\n"
            + f"Contract End Date:\n{account.contract_end_date or 'Not calculated.'}\n\n"
            + f"Remaining Contract Months:\n{account.remaining_contract_months or '0'}\n\n"
            + f"Summary:\n{result.get('summary', '')}\n\n"
            + f"Early Termination Fee:\n{etf_note}\n\n"
            + f"Applicable Fees:\n{applicable_fees or 'No applicable fees returned.'}\n\n"
            + f"Equipment Billing:\n{equipment_note}\n\n"
            + f"Accelerated Fees:\n{accelerated_note}\n\n"
            + f"Annual Fees:\n{annual_fees or 'No annual fees returned.'}\n\n"
            + f"Evidence:\n{evidence or 'No evidence returned.'}\n\n"
            + f"Questions:\n{questions or 'None.'}"
        )
        self.persist()
        self.load_account(account)
        self.refresh_accounts()
        self.status.set("Analysis complete. Review and edit the fields before billing.")

    def analysis_failed(self, detail):
        self.status.set("Analysis failed.")
        messagebox.showerror("Analysis failed", detail[:4000])

    def recalculate_applicable_fees(self, account, result):
        details = result.get("applicable_fee_details", [])
        if not isinstance(details, list) or not details:
            details = applicable_details_from_result_text(result)
            result["applicable_fee_details"] = details
        if not details:
            return
        line_items = {key: "0.00" for key, _label in APPLICABLE_LINE_FIELDS}
        for item in details:
            key = applicable_line_key(item.get("fee_name", ""))
            if key:
                amount = normalize_applicable_amount(key, item.get("amount", 0))
                line_items[key] = money(amount)
                item["amount"] = amount
        account.applicable_line_items = line_items
        total = sum(to_money(value) for value in line_items.values())
        account.fees["applicable_fees"] = money(total)
        result["applicable_fees"] = total

    def recalculate_accelerated_fees(self, account, result):
        statement_details = result.get("accelerated_statement_details", [])
        remaining = remaining_contract_months(account.cancellation_date, account.contract_end_date)
        if isinstance(statement_details, list) and statement_details:
            eligible_values = []
            for item in statement_details:
                excluded = to_money(item.get("ach_reject_fees", 0)) + to_money(item.get("pci_non_validation_fees", 0))
                if item.get("fees_charged") is not None:
                    eligible = to_money(item.get("fees_charged", 0)) - excluded
                    item["eligible_fees"] = eligible
                else:
                    eligible = to_money(item.get("eligible_fees", 0)) - to_money(item.get("pci_non_validation_fees", 0))
                    item["eligible_fees"] = eligible
                eligible_values.append(abs(to_money(eligible)))
            monthly_average = abs(sum(eligible_values) / len(eligible_values))
        else:
            detail = result.get("accelerated_fee_detail", {})
            monthly_average = abs(to_money(detail.get("monthly_average", 0)))
        total = abs(monthly_average * remaining)
        account.fees["accelerated_fees"] = money(total)
        result["accelerated_fees"] = total
        result["statement_count_used"] = len(statement_details) if isinstance(statement_details, list) and statement_details else result.get("statement_count_used", 0)
        detail = result.setdefault("accelerated_fee_detail", {})
        detail["monthly_average"] = monthly_average
        detail["remaining_months"] = remaining
        detail["calculation"] = f"${monthly_average:,.2f} average eligible monthly fees x {remaining} remaining months = ${total:,.2f}"

    def recalculate_annual_fees(self, account, result):
        details = result.get("annual_fee_details", [])
        if not isinstance(details, list):
            return
        for idx, item in enumerate(details[:2], start=1):
            amount = to_money(item.get("fee_amount", 0))
            count = count_annual_billings(item.get("billing_month", ""), account.cancellation_date, account.contract_end_date)
            total = amount * count
            item["remaining_billings"] = count
            item["total"] = total
            account.fees[f"annual_fee_{idx}"] = money(total)
            result[f"annual_fee_{idx}"] = total
        for idx in range(len(details[:2]) + 1, 3):
            account.fees[f"annual_fee_{idx}"] = "0.00"
            result[f"annual_fee_{idx}"] = 0

    def save_current(self, silent=False):
        account = self.selected_account()
        if not account:
            return
        for key, (var, fee) in self.vars.items():
            if fee:
                account.fees[key] = money(var.get())
            elif key in {"mrf_signed_date", "cancellation_date", "contract_end_date"}:
                setattr(account, key, format_date(var.get()))
            else:
                setattr(account, key, var.get().strip())
        account.contract_end_date = contract_end_date(account.mrf_signed_date, account.contract_months)
        account.remaining_contract_months = str(remaining_contract_months(account.cancellation_date, account.contract_end_date))
        account.applicable_line_items = {key: money(var.get()) for key, var in self.applicable_vars.items()}
        account.fees["applicable_fees"] = money(sum(to_money(value) for value in account.applicable_line_items.values()))
        account.equipment_returned = self.equipment_returned_var.get() == "1"
        if account.equipment_returned:
            account.fees["equipment_billing"] = "0.00"
        account.status = self.status_var.get()
        account.reject_code = self.reject_code_var.get().strip()
        if account.status not in {"Rejected", "Collections"}:
            account.reject_code = ""
            self.reject_code_var.set("")
        account.documents = self.scan_documents(account)
        self.persist()
        self.refresh_accounts()
        if not silent:
            self.status.set("Saved.")

    def update_total(self):
        total = 0.0
        for key, (_label) in FEE_FIELDS:
            var, _fee = self.vars.get(key, (None, None))
            if var is not None:
                total += to_money(var.get())
        account = self.selected_account()
        if self.status_var.get() == "Waived":
            total = 0.0
        elif account:
            total -= account.total_cleared_billing()
        total = max(0.0, total)
        if hasattr(self, "total_var"):
            self.total_var.set(f"${total:,.2f}")

    def on_status_changed(self, _event=None):
        account = self.selected_account()
        if account:
            account.status = self.status_var.get()
            if account.status not in {"Rejected", "Collections"}:
                account.reject_code = ""
                self.reject_code_var.set("")
            self.persist()
        self.update_total()
        self.refresh_accounts()

    def update_applicable_total_from_lines(self):
        if "applicable_fees" not in self.vars or not self.applicable_vars:
            return
        total = sum(to_money(var.get()) for var in self.applicable_vars.values())
        self.vars["applicable_fees"][0].set(money(total))

    def update_contract_dates(self):
        if "mrf_signed_date" not in self.vars or "contract_months" not in self.vars:
            return
        if "contract_end_date" not in self.vars or "remaining_contract_months" not in self.vars:
            return
        signed = self.vars["mrf_signed_date"][0].get()
        months = self.vars["contract_months"][0].get()
        end_date = contract_end_date(signed, months)
        self.set_entry_value("contract_end_date", end_date)
        cancel_date = self.vars["cancellation_date"][0].get() if "cancellation_date" in self.vars else ""
        self.set_entry_value("remaining_contract_months", str(remaining_contract_months(cancel_date, end_date)))

    def on_equipment_returned_changed(self):
        self.apply_equipment_returned_state()
        self.update_total()

    def apply_equipment_returned_state(self):
        if not hasattr(self, "equipment_returned_var"):
            return
        var, _fee = self.vars.get("equipment_billing", (None, None))
        entry = self.entries.get("equipment_billing")
        if var is None or entry is None:
            return
        if self.equipment_returned_var.get() == "1":
            var.set("0.00")
            entry.configure(state="disabled")
        else:
            entry.configure(state="normal")

    def open_settings(self):
        SettingsDialog(self, self.settings, self.save_settings)

    def open_notes(self):
        account = self.selected_account()
        if not account:
            messagebox.showinfo("Select an account", "Add or select an account first.")
            return
        NotesDialog(self, account, lambda: (self.persist(), self.status.set("Analysis notes saved.")))

    def open_documents(self):
        account = self.selected_account()
        if not account:
            messagebox.showinfo("Select an account", "Add or select an account first.")
            return
        account.documents = self.scan_documents(account)
        DocumentsDialog(self, account, account.documents, self.open_account_folder)

    def open_billing_attempts(self):
        account = self.selected_account()
        if not account:
            messagebox.showinfo("Select an account", "Add or select an account first.")
            return
        BillingAttemptsDialog(self, account, self.save_billing_attempts)

    def save_billing_attempts(self):
        account = self.selected_account()
        if account:
            account.successful_billing_attempts = money(account.total_cleared_billing())
        self.persist()
        self.update_total()
        self.refresh_accounts()
        self.status.set("Billing attempts saved.")

    def save_settings(self, settings):
        global ACCOUNT_ROOT
        self.settings = settings
        ACCOUNT_ROOT = Path(self.settings.get("account_root") or str(DEFAULT_ACCOUNT_ROOT)).expanduser()
        ACCOUNT_ROOT.mkdir(parents=True, exist_ok=True)
        write_json(SETTINGS_FILE, self.settings)
        self.sync_accounts_from_folders()
        self.refresh_accounts()
        self.status.set(f"Settings saved. Account folder: {ACCOUNT_ROOT}")

    def persist(self):
        write_json(DATA_FILE, [a.__dict__ for a in self.accounts])


if __name__ == "__main__":
    app = App()
    app.mainloop()
