import unittest

from fastcall.application.contact_import import (
    parse_contact_file,
    validate_contact_rows,
)
from fastcall.domain.phone_numbers import normalize_e164
from fastcall_core.domain.errors import RobotConfigError


VARIABLES = [
    {"key": "user_name", "type": "string", "required": True},
    {"key": "remaining_amount", "type": "decimal", "required": False},
    {"key": "vip", "type": "boolean", "required": False},
]


def csv_bytes(text):
    return text.encode("utf-8")


def parse(text):
    return parse_contact_file("contacts.csv", csv_bytes(text))


class ContactImportTests(unittest.TestCase):
    def test_valid_csv_parses_and_converts_variables(self):
        rows = parse(
            "phone,customer_contact_id,user_name,remaining_amount,vip\n"
            "+8613800138000,GD001,王先生,5537,true\n"
            "+8613900139000,,李女士,1200.50,否\n"
        )
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertEqual(preview.errors, [])
        self.assertEqual(len(preview.contacts), 2)
        self.assertEqual(preview.contacts[0]["variables"]["remaining_amount"], "5537")
        self.assertIs(preview.contacts[0]["variables"]["vip"], True)
        self.assertIs(preview.contacts[1]["variables"]["vip"], False)
        self.assertIsNone(preview.contacts[1]["customer_contact_id"])
        self.assertEqual(preview.total_rows, 2)

    def test_header_errors_unknown_duplicate_and_missing_phone(self):
        rows = parse("phone,phone,unknown_col\n+8613800138000,+8613800138000,x\n")
        preview = validate_contact_rows(rows, [], "86")
        codes = {error.code for error in preview.errors}
        self.assertIn("HEADER_DUPLICATE", codes)
        self.assertIn("HEADER_UNKNOWN", codes)

        rows = parse("user_name\n王先生\n")
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertIn("HEADER_PHONE_REQUIRED", {error.code for error in preview.errors})

    def test_row_level_errors_carry_row_numbers(self):
        rows = parse(
            "phone,customer_contact_id,user_name,remaining_amount\n"
            "+8613800138000,GD001,王先生,abc\n"
            "bad-phone,GD002,李女士,100\n"
            "+8613900139000,GD003,,100\n"
        )
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertEqual(len(preview.contacts), 0)
        by_row = {error.row: error.code for error in preview.errors}
        self.assertEqual(by_row[2], "VARIABLE_TYPE_INVALID")
        self.assertEqual(by_row[3], "PHONE_INVALID")
        self.assertEqual(by_row[4], "VARIABLE_VALIDATION_FAILED")

    def test_international_digits_without_plus_are_accepted(self):
        self.assertEqual(normalize_e164("19093900003", "1"), "+19093900003")
        self.assertEqual(normalize_e164("8613800138000", "86"), "+8613800138000")

        rows = parse(
            "phone,customer_contact_id,user_name,remaining_amount\n"
            "19093900003,GD001,王先生,1000\n"
        )
        preview = validate_contact_rows(rows, VARIABLES, "1")
        self.assertEqual(preview.errors, [])
        self.assertEqual(preview.contacts[0]["phone"], "+19093900003")

    def test_national_number_with_ambiguous_country_code_is_still_rejected(self):
        with self.assertRaises(RobotConfigError):
            normalize_e164("9093900003", "1")
        with self.assertRaises(RobotConfigError):
            normalize_e164("19999999999", "1")

    def test_duplicate_phone_and_customer_id_detection(self):
        rows = parse(
            "phone,customer_contact_id,user_name\n"
            "+8613800138000,GD001,王先生\n"
            "+8613800138000,GD002,王先生\n"
        )
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertEqual(len(preview.contacts), 1)
        self.assertEqual(len(preview.duplicates), 1)
        self.assertEqual(preview.duplicates[0]["phone_last4"], "8000")
        self.assertNotIn("phone", preview.duplicates[0])

    def test_customer_id_duplicate_detected_even_when_phone_invalid(self):
        rows = parse(
            "phone,customer_contact_id,user_name\n"
            "bad-phone,G1,王先生\n"
            "+8613900139000,G1,李女士\n"
        )
        preview = validate_contact_rows(rows, VARIABLES, "86")
        codes = {error.code for error in preview.errors}
        self.assertIn("PHONE_INVALID", codes)
        self.assertIn("CONTACT_ID_DUPLICATE", codes)

    def test_gbk_csv_is_accepted(self):
        text = "phone,user_name\n+8613800138000,王先生\n"
        rows = parse_contact_file("contacts.csv", text.encode("gb18030"))
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertEqual(preview.errors, [])
        self.assertEqual(preview.contacts[0]["variables"]["user_name"], "王先生")

    def test_xlsx_round_trip(self):
        import io
        import openpyxl
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "contacts"
        sheet.append(["phone", "user_name"])
        sheet.append(["+8613800138000", "王先生"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        rows = parse_contact_file("contacts.xlsx", buffer.getvalue())
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertEqual(preview.errors, [])
        self.assertEqual(len(preview.contacts), 1)

    def test_rejects_unsupported_extension_and_empty_file(self):
        with self.assertRaises(RobotConfigError) as caught:
            parse_contact_file("contacts.txt", b"phone\n")
        self.assertEqual(caught.exception.code, "IMPORT_FILE_TYPE")
        with self.assertRaises(RobotConfigError) as caught:
            parse_contact_file("contacts.csv", b"")
        self.assertEqual(caught.exception.code, "IMPORT_FILE_EMPTY")

    def test_row_limit(self):
        lines = ["phone,user_name"] + [f"+861380013{i:04d},王先生" for i in range(501)]
        rows = parse("\n".join(lines))
        preview = validate_contact_rows(rows, VARIABLES, "86")
        self.assertIn("IMPORT_TOO_LARGE", {error.code for error in preview.errors})


if __name__ == "__main__":
    unittest.main()
