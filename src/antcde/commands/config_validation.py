from typing import Any, Dict, List

from antcde.exceptions import ValidationError


def validate_and_normalize_tables_config(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Validate app-config structure and return normalized tables list."""
    if not isinstance(data, dict):
        raise ValidationError("Config root must be a JSON object")

    tables = data.get("tables")
    if not isinstance(tables, list):
        raise ValidationError("Config must contain a 'tables' array")

    normalized_tables: List[Dict[str, Any]] = []
    for table_index, table in enumerate(tables):
        if not isinstance(table, dict):
            raise ValidationError(f"Table at index {table_index} must be an object")

        table_name = table.get("name")
        if not isinstance(table_name, str) or not table_name.strip():
            raise ValidationError(
                f"Table at index {table_index} must contain a non-empty 'name'"
            )

        columns = table.get("columns")
        if not isinstance(columns, list):
            raise ValidationError(
                f"Table '{table_name}' must contain a 'columns' array"
            )

        normalized_columns: List[Dict[str, Any]] = []
        for column_index, column in enumerate(columns):
            if not isinstance(column, dict):
                raise ValidationError(
                    f"Column {column_index} in table '{table_name}' must be an object"
                )

            column_name = column.get("name")
            column_type = column.get("type")

            if not isinstance(column_name, str) or not column_name.strip():
                raise ValidationError(
                    f"Column {column_index} in table '{table_name}' must have a non-empty 'name'"
                )
            if not isinstance(column_type, str) or not column_type.strip():
                raise ValidationError(
                    f"Column '{column_name}' in table '{table_name}' must have a non-empty 'type'"
                )

            normalized_column = dict(column)
            normalized_column["name"] = column_name.strip()
            normalized_column["type"] = column_type.strip()
            normalized_column["required"] = bool(column.get("required", False))
            normalized_columns.append(normalized_column)

        normalized_table = dict(table)
        normalized_table["name"] = table_name.strip()
        normalized_table["columns"] = normalized_columns
        normalized_tables.append(normalized_table)

    return normalized_tables
