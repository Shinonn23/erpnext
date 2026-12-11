import json
import unittest
from pathlib import Path
from unittest.mock import patch

from erpnext.regional.thailand.utils import amount_to_text, finalize_address_dict, full_thai_date


class TestEnglishSystemOutput(unittest.TestCase):
	def test_currency_defaults_to_english_and_explicit_thai_still_works(self):
		self.assertEqual(
			amount_to_text(123.45, currency="THB"), "One Hundred And Twenty-Three Baht, Forty-Five Satang"
		)
		for amount, expected in [
			(450, "Four Hundred And Fifty Baht, Zero Satang"),
			(0, "Zero Baht, Zero Satang"),
			(-1.50, "Minus One Baht, Fifty Satang"),
			("1.005", "One Baht, One Satang"),
			("0.999", "One Baht, Zero Satang"),
		]:
			self.assertEqual(amount_to_text(amount, currency="THB"), expected)
		self.assertRegex(amount_to_text(123.45, currency="THB", lang="th"), "[\u0e00-\u0e7f]")
		self.assertEqual(full_thai_date("2026-10-17"), "17 October 2569")
		self.assertEqual(full_thai_date(None), "")

	def test_generated_address_labels_are_english_and_data_is_preserved(self):
		with patch("erpnext.regional.thailand.utils.get_prefix_for_address", return_value=("", "", "")):
			address = finalize_address_dict({
				"vBranchTitleName": "Company", "vBranchName": "Example", "vHouseNumber": "12",
				"vBuildingName": "อาคารทดสอบ", "vFloorNumber": "3", "vVillageName": "Example",
				"vRoomNumber": "A", "vMooNumber": "5", "vSoiName": "7", "vStreetName": "Example",
				"vThambol": "Test", "vAmphur": "Test", "vProvince": "กรุงเทพมหานคร", "vPostCode": "10000",
			})
		self.assertEqual(
			address["address_line1"],
			"12 Village Example Soi 7 Moo 5 Building อาคารทดสอบ Floor 3 Room A Road Example",
		)
		self.assertEqual(address["state"], "กรุงเทพมหานคร")

	def test_tax_report_templates_and_system_help_have_no_thai(self):
		regional = Path(__file__).resolve().parents[2]
		for name in ("purchase_tax_report", "sales_tax_report", "pnd3", "pnd53"):
			text = (regional / f"report/{name}/{name}.html").read_text()
			self.assertNotRegex(text, "[\u0e00-\u0e7f]")
			if name.endswith("_report"):
				self.assertIn("Year (B.E.)", text)
				self.assertIn("Grand Total", text)
		metadata = json.loads((regional / "doctype/withholding_tax_items/withholding_tax_items.json").read_text())
		self.assertNotRegex(json.dumps(metadata, ensure_ascii=False), "[\u0e00-\u0e7f]")


if __name__ == "__main__":
	unittest.main()
