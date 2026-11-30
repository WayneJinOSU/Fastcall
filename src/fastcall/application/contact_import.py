import csv
import datetime
import io
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from fastcall.domain.contact_variables import validate_contact_variables
from fastcall.domain.phone_numbers import normalize_e164
from fastcall_core.domain.errors import RobotConfigError


RESERVED_COLUMNS = ("phone", "customer_contact_id")
MAX_IMPORT_ROWS = 500
TRUE_VALUES = {"true", "1", "yes", "y", "是"}
FALSE_VALUES = {"false", "0", "no", "n", "否"}


@dataclass
class RowError:
    row: int
    column: str
    code: str
    message: str

    def as_dict(self):
        return {"row": self.row, "column": self.column, "code": self.code, "message": self.message}


@dataclass
class ImportPreview:
    contacts: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    total_rows: int = 0

    def as_dict(self):
        return {
            "total_rows": self.total_rows,
            "valid_count": len(self.contacts),
            "errors": [error.as_dict() for error in self.errors],
            "duplicates": self.duplicates,
        }


def _decode_csv(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return content.decode("gb18030")
        except UnicodeDecodeError:
            raise RobotConfigError(
                "IMPORT_FILE_ENCODING", "CSV 解码失败，请另存为 UTF-8 CSV"
            )


def _xlsx_rows(content: bytes):
    try:
        import openpyxl
    except ImportError:
        raise RobotConfigError("IMPORT_XLSX_UNAVAILABLE", "服务端未安装 XLSX 解析组件")
    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(content), read_only=True, data_only=True
        )
    except Exception:
        raise RobotConfigError("IMPORT_FILE_FORMAT", "XLSX 文件无法解析")
    sheet = workbook["contacts"] if "contacts" in workbook.sheetnames else workbook.active
    rows = []
    try:
        for values in sheet.iter_rows(values_only=True):
            rows.append(["" if value is None else value for value in values])
    finally:
        workbook.close()
    return rows


def _csv_rows(content: bytes):
    text = _decode_csv(content)
    try:
        return [row for row in csv.reader(io.StringIO(text))]
    except csv.Error:
        raise RobotConfigError("IMPORT_FILE_FORMAT", "CSV 解析失败，请检查文件格式或超大单元格")


def parse_contact_file(filename: str, content: bytes) -> list[tuple[int, list]]:
    suffix = (filename or "").rsplit(".", 1)[-1].lower()
    if suffix == "csv":
        rows = _csv_rows(content)
    elif suffix == "xlsx":
        rows = _xlsx_rows(content)
    else:
        raise RobotConfigError("IMPORT_FILE_TYPE", "仅支持 .csv 或 .xlsx 文件")
    if not rows:
        raise RobotConfigError("IMPORT_FILE_EMPTY", "文件为空")
    result = []
    for index, row in enumerate(rows, start=1):
        cells = [str(cell).strip() if cell is not None else "" for cell in row]
        if any(cells):
            result.append((index, cells))
    if not result:
        raise RobotConfigError("IMPORT_FILE_EMPTY", "文件为空")
    return result


def _convert_variable(definition, raw, row, errors):
    key = definition["key"]
    kind = definition.get("type", "string")
    if raw in (None, ""):
        return raw
    try:
        if kind == "integer":
            return int(str(raw).strip())
        if kind == "decimal":
            return str(Decimal(str(raw).strip()))
        if kind == "boolean":
            value = str(raw).strip().lower()
            if value in TRUE_VALUES:
                return True
            if value in FALSE_VALUES:
                return False
            raise ValueError(raw)
        if kind == "datetime":
            datetime.datetime.fromisoformat(str(raw).strip())
            return str(raw).strip()
        return str(raw)
    except (ValueError, InvalidOperation):
        errors.append(RowError(row, key, "VARIABLE_TYPE_INVALID", f"变量 {key} 类型应为 {kind}"))
        return raw


def validate_contact_rows(rows, variable_definitions, default_country_code):
    preview = ImportPreview()
    header_row, headers = rows[0]
    seen_headers = set()
    for header in headers:
        if not header:
            preview.errors.append(RowError(header_row, "", "HEADER_EMPTY", "存在空表头"))
        elif header in seen_headers:
            preview.errors.append(RowError(header_row, header, "HEADER_DUPLICATE", f"重复表头: {header}"))
        seen_headers.add(header)
    known = RESERVED_COLUMNS + tuple(
        definition.get("key") for definition in variable_definitions or []
    )
    for header in headers:
        if header and header not in known:
            preview.errors.append(RowError(header_row, header, "HEADER_UNKNOWN", f"未知列: {header}"))
    if "phone" not in headers:
        preview.errors.append(RowError(header_row, "phone", "HEADER_PHONE_REQUIRED", "缺少必填列 phone"))
    if preview.errors:
        return preview

    seen_phones = {}
    seen_ids = {}
    for row_number, cells in rows[1:]:
        record = dict(zip(headers, cells))
        preview.total_rows += 1
        customer_id = record.get("customer_contact_id") or ""
        if customer_id:
            if customer_id in seen_ids:
                preview.errors.append(RowError(
                    row_number, "customer_contact_id", "CONTACT_ID_DUPLICATE",
                    f"工单号 {customer_id} 在文件内重复",
                ))
                continue
            seen_ids[customer_id] = row_number
        phone_raw = record.get("phone", "")
        if not phone_raw:
            preview.errors.append(RowError(row_number, "phone", "PHONE_REQUIRED", "号码为空"))
            continue
        try:
            phone = normalize_e164(phone_raw, default_country_code)
        except RobotConfigError:
            preview.errors.append(RowError(row_number, "phone", "PHONE_INVALID", f"号码无效（尾号 {phone_raw[-4:] if phone_raw else ''}）"))
            continue
        if phone in seen_phones:
            preview.duplicates.append({
                "row": row_number, "phone_last4": phone[-4:], "first_row": seen_phones[phone],
            })
            continue
        seen_phones[phone] = row_number

        customer_id = record.get("customer_contact_id") or ""
        variables = {}
        row_failed = False
        for definition in variable_definitions or []:
            key = definition["key"]
            value = _convert_variable(definition, record.get(key, ""), row_number, preview.errors)
            variables[key] = value
        if any(error.row == row_number for error in preview.errors):
            continue
        try:
            variables = validate_contact_variables(variable_definitions, variables)
        except RobotConfigError as error:
            preview.errors.append(RowError(row_number, "", "VARIABLE_VALIDATION_FAILED", error.message))
            continue
        preview.contacts.append({
            "customer_contact_id": customer_id or None,
            "phone": phone,
            "variables": variables,
            "row": row_number,
        })
    if preview.total_rows > MAX_IMPORT_ROWS:
        preview.errors.append(RowError(0, "", "IMPORT_TOO_LARGE", f"单文件最多 {MAX_IMPORT_ROWS} 行"))
    return preview


def validate_variables_against_definitions(contacts, variable_definitions):
    for contact in contacts:
        validate_contact_variables(variable_definitions, contact["variables"])
