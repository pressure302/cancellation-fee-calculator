import unittest
from datetime import date, timedelta
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "cancel_fee_calculator.pyw"

loader = SourceFileLoader("cancel_fee_calculator", str(APP_PATH))
spec = spec_from_loader(loader.name, loader)
app = module_from_spec(spec)
loader.exec_module(app)


class BillingRuleTests(unittest.TestCase):
    def test_contract_end_date_preserves_month_end_safely(self):
        self.assertEqual(app.contract_end_date("01/31/2024", "1"), "02/29/2024")
        self.assertEqual(app.contract_end_date("04/15/2024", "36"), "04/15/2027")

    def test_remaining_contract_months_uses_whole_month_difference(self):
        self.assertEqual(app.remaining_contract_months("10/07/2025", "07/09/2029"), 45)
        self.assertEqual(app.remaining_contract_months("07/09/2029", "07/09/2029"), 0)

    def test_annual_billing_count_starts_after_cancellation_year(self):
        self.assertEqual(app.count_annual_billings("June", "10/07/2025", "07/09/2029"), 4)
        self.assertEqual(app.count_annual_billings("December", "10/07/2025", "07/09/2029"), 3)

    def test_applicable_fee_details_can_be_recovered_from_evidence_text(self):
        result = {
            "evidence": [
                {
                    "field": "applicable_fees",
                    "source": "Synthetic MRF page 1",
                    "detail": (
                        "Equipment Application $10.00, File Build Fee $20.00, "
                        "Programming Fee $30.00, Installation Fee $40.00."
                    ),
                }
            ]
        }
        details = app.applicable_details_from_result_text(result)
        self.assertEqual(len(details), 4)
        self.assertEqual(sum(app.to_money(item["amount"]) for item in details), 100.00)

    def test_installation_fee_ocr_guardrail_removes_spurious_99_cents(self):
        self.assertEqual(app.normalize_applicable_amount("installation_fee", "199.99"), 199.00)
        self.assertEqual(app.normalize_applicable_amount("programming_fee", "199.99"), 199.99)

    def test_equipment_billing_guardrail_rejects_fee_schedule_evidence(self):
        suspicious_result = {
            "equipment_billing": 300,
            "equipment_billing_detail": {
                "equipment": "Synthetic Device",
                "retail_value": 300,
                "source": "Fee schedule / ISO deploy line",
            },
            "evidence": [],
        }
        supported_result = {
            "equipment_billing": 300,
            "equipment_billing_detail": {
                "equipment": "Synthetic Terminal",
                "retail_value": 300,
                "source": "MRF equipment placement retail value",
            },
            "evidence": [],
        }
        self.assertFalse(app.equipment_billing_is_supported(suspicious_result))
        self.assertTrue(app.equipment_billing_is_supported(supported_result))

    def test_net_due_subtracts_cleared_attempts_and_waived_status_zeroes_total(self):
        account = app.Account(id="test", dba="Demo Merchant", merchant_id="000000")
        account.fees["early_termination_fee"] = "500.00"
        account.fees["applicable_fees"] = "100.00"
        account.billing_attempts = [
            {"amount": "125.00", "date": "01/01/2026", "status": "Cleared"},
            {"amount": "50.00", "date": "01/02/2026", "status": "Pending"},
        ]
        self.assertEqual(account.net_due(), 475.00)
        account.status = "Waived"
        self.assertEqual(account.net_due(), 0.00)

    def test_stale_pending_billing_detection(self):
        old_date = (date.today() - timedelta(days=15)).strftime("%m/%d/%Y")
        recent_date = (date.today() - timedelta(days=3)).strftime("%m/%d/%Y")
        account = app.Account(id="test", dba="Demo Merchant", merchant_id="000000")
        account.billing_attempts = [{"amount": "25.00", "date": recent_date, "status": "Pending"}]
        self.assertFalse(account.has_stale_pending_billing())
        account.billing_attempts.append({"amount": "25.00", "date": old_date, "status": "Pending"})
        self.assertTrue(account.has_stale_pending_billing())
        account.billing_attempts[-1]["status"] = "Reject"
        self.assertFalse(account.has_stale_pending_billing())


if __name__ == "__main__":
    unittest.main()
