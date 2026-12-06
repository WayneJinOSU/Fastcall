from sqlalchemy import func


def case_sensitive_contains(column, search, dialect_name):
    if dialect_name == "mysql":
        column = column.collate("utf8mb4_bin")
    return func.instr(column, search) > 0
