import html
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Union

try:
    from bot.services import setting_services
except ImportError:
    setting_services = None

logger = logging.getLogger(__name__)


@dataclass
class PublishOptions:
    silent: bool = True
    pin: bool = False
    auto_index_sync: bool = True
    notify_group: bool = True
    notify_admins: bool = False
    force_number: bool = False
    custom_symbol: Optional[str] = None
    symbol_scope: str = "both"
    override_channel_id: Optional[Union[str, int]] = None
    publish_mode: str = "standard"
    reply_markup_style: str = "index_link"


PUBLICATION_PRESET_MODES: Dict[str, Dict[str, Any]] = {
    "standard": {
        "name": "النمط المعياري (الافتراضي)",
        "description": "نشر هادئ مع مزامنة الفهرست وإشعار مجموعة المناقشة",
        "options": PublishOptions(
            silent=True,
            pin=False,
            auto_index_sync=True,
            notify_group=True,
            publish_mode="standard",
        ),
    },
    "quick": {
        "name": "النشر السريع الأوتوماتيكي",
        "description": "تخطي التأكيدات مع اعتماد الترقيم الذكي والنشر الصامت",
        "options": PublishOptions(
            silent=True,
            pin=False,
            auto_index_sync=True,
            notify_group=False,
            publish_mode="quick",
        ),
    },
    "formal": {
        "name": "النشر الرسمي المعلن",
        "description": "نشر مع صوت إشعار بالقناة وتثبيت المنشور وتنبيه القروب",
        "options": PublishOptions(
            silent=False,
            pin=True,
            auto_index_sync=True,
            notify_group=True,
            notify_admins=True,
            publish_mode="formal",
        ),
    },
    "stealth": {
        "name": "الأرشفة الصامتة التامة",
        "description": "نشر بدون أي إشعارات أو تنبيهات في أي مكان مع تحديث الفهرس فقط",
        "options": PublishOptions(
            silent=True,
            pin=False,
            auto_index_sync=True,
            notify_group=False,
            notify_admins=False,
            publish_mode="stealth",
        ),
    },
}


async def resolve_publish_options(
    admin_id: Optional[int] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> PublishOptions:
    opts = PublishOptions()

    if admin_id and setting_services:
        try:
            prefs = await setting_services.get_admin_preferences(admin_id)
            if prefs:
                opts.silent = getattr(prefs, "silent_mode", True)
                opts.auto_index_sync = getattr(prefs, "auto_pin_index", 1) == 1
                if getattr(prefs, "quick_publish", False):
                    opts.publish_mode = "quick"
        except Exception as e:
            logger.warning("Could not resolve admin preferences for publishing: %s", e)

    if overrides:
        for k, v in overrides.items():
            if hasattr(opts, k) and v is not None:
                setattr(opts, k, v)

    return opts


def get_preset_modes_list() -> List[Dict[str, Any]]:
    return [
        {
            "id": k,
            "name": v["name"],
            "description": v["description"],
        }
        for k, v in PUBLICATION_PRESET_MODES.items()
    ]


def get_options_for_preset(preset_id: str) -> PublishOptions:
    preset = PUBLICATION_PRESET_MODES.get(preset_id)
    if preset:
        base_opts = preset["options"]
        return PublishOptions(**asdict(base_opts))
    return PublishOptions()


def options_to_dict(opts: PublishOptions) -> Dict[str, Any]:
    return asdict(opts)


def dict_to_options(data: Dict[str, Any]) -> PublishOptions:
    clean_data = {k: v for k, v in data.items() if hasattr(PublishOptions, k)}
    return PublishOptions(**clean_data)


def toggle_option_flag(opts: PublishOptions, flag_name: str) -> PublishOptions:
    valid_flags = ("silent", "pin", "auto_index_sync", "notify_group", "notify_admins", "force_number")
    if flag_name in valid_flags:
        current_val = getattr(opts, flag_name, False)
        setattr(opts, flag_name, not current_val)
    return opts


def format_options_summary(opts: PublishOptions) -> str:
    silent_text = "صامت 🔕 (بدون رنين)" if opts.silent else "مع إشعار 🔔 (رنين للطلاب)"
    pin_text = "مثبت 📌" if opts.pin else "غير مثبت ⚪"
    sync_text = "مفعلة 🔄 (تحديث فوري)" if opts.auto_index_sync else "معطلة ⏸️"
    notify_text = "إرسال تبليغ 📢" if opts.notify_group else "بدون تبليغ 🔕"
    number_text = "فرض الرقم المختار ⚠️" if opts.force_number else "تحقق تلقائي من التكرار ✅"

    symbol_info = f"<code>{html.escape(opts.custom_symbol)}</code>" if opts.custom_symbol else "الافتراضي للمادة"

    mode_name = PUBLICATION_PRESET_MODES.get(opts.publish_mode, {}).get("name", opts.publish_mode)

    return (
        "⚙️ <b>خيارات وسياسة نشر المحاضرة:</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"• نمط النشر: <b>{html.escape(mode_name)}</b>\n"
        f"• تنبيه القناة: <b>{silent_text}</b>\n"
        f"• تثبيت المنشور: <b>{pin_text}</b>\n"
        f"• مزامنة الفهرست: <b>{sync_text}</b>\n"
        f"• قروب المناقشة: <b>{notify_text}</b>\n"
        f"• سياسة الترقيم: <b>{number_text}</b>\n"
        f"• الرمز المعتمد: <b>{symbol_info}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>يمكنك النقر على الأزرار بالأسفل لتبديل أي خيار قبل النشر النهائي.</i>"
    )