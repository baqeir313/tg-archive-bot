"""
محرك أدوات تقليب الصفحات الموحد (Reusable Pagination Engine).
المسؤوليات:
- حساب مؤشرات التقليب والصفحات الإجمالية لأي قائمة عناصر بدقة.
- تقطيع القوائم (Slicing) ديناميكياً بحسب رقم الصفحة المطلوب وحجم العناصر.
- توليد صف أزرار التنقل القياسي (السابق / العداد / التالي) بمرونة عبر تمرير مولد Callback مخصص.
"""

import math
from typing import TypeVar, Sequence, Callable
from aiogram.types import InlineKeyboardButton

from .common import noop_button

T = TypeVar("T")


def get_pagination_bounds(
    total_items: int,
    page: int = 1,
    per_page: int = 8,
) -> tuple[int, int, int, int]:
    """
    حساب حدود الصفحة الإجمالية.
    المخرجات: (الصفحة الفعلية، إجمالي الصفحات، بداية النطاق، نهاية النطاق).
    """
    total_pages = max(1, math.ceil(total_items / per_page))
    current_page = max(1, min(page, total_pages))
    start_idx = (current_page - 1) * per_page
    end_idx = start_idx + per_page
    return current_page, total_pages, start_idx, end_idx


def paginate_sequence(
    items: Sequence[T],
    page: int = 1,
    per_page: int = 8,
) -> tuple[list[T], int, int]:
    """
    تقطيع القائمة وإرجاع عناصر الصفحة المحددة مع بيانات الحالة.
    المخرجات: (العناصر المقتطعة، الصفحة الحالية، إجمالي الصفحات).
    """
    current_page, total_pages, start_idx, end_idx = get_pagination_bounds(
        len(items), page, per_page
    )
    return list(items[start_idx:end_idx]), current_page, total_pages


def build_pagination_row(
    page: int,
    total_pages: int,
    callback_builder: Callable[[int], str],
    prev_text: str = "‹ السابق",
    next_text: str = "التالي ›",
) -> list[InlineKeyboardButton]:
    """
    بناء صف أزرار التقليب القياسي (السابق، العداد الخامل، التالي).
    يتم إرجاع قائمة فارغة إذا كانت كل العناصر تقع في صفحة واحدة فقط.
    """
    if total_pages <= 1:
        return []

    row: list[InlineKeyboardButton] = []

    # 1. زر الانتقال للصفحة السابقة
    if page > 1:
        row.append(
            InlineKeyboardButton(
                text=prev_text,
                callback_data=callback_builder(page - 1),
            )
        )

    # 2. عداد الصفحة الحالية من الإجمالي (زر خامل للعرض فقط)
    row.append(noop_button(f"{page} / {total_pages}"))

    # 3. زر الانتقال للصفحة التالية
    if page < total_pages:
        row.append(
            InlineKeyboardButton(
                text=next_text,
                callback_data=callback_builder(page + 1),
            )
        )

    return row


__all__ = [
    "get_pagination_bounds",
    "paginate_sequence",
    "build_pagination_row",
]