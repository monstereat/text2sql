from decimal import Decimal, InvalidOperation


def parse_decimal_filter(value):
    """Parse a finite numeric filter without accepting NaN or infinity."""
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("数值筛选请输入有效数字。") from exc
    if not parsed.is_finite():
        raise ValueError("数值筛选请输入有效数字。")
    return parsed
