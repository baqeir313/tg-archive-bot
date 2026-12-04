from bot.services.import_engine import exam_hub as _canonical_exam_hub
for _public_name in _canonical_exam_hub.__all__:
    globals()[_public_name] = getattr(_canonical_exam_hub, _public_name)
__all__ = list(_canonical_exam_hub.__all__)


# =====================================================================
# بنك الملخصات الموحد (التميز والذكاء الاصطناعي)
# =====================================================================
def render_unified_bank_post(published_bundles: list[dict]) -> str:
    """توليد رسالة بنك الملخصات الموحدة بتصميم الاقتباسات مع خط فاصل بين الكليتين."""
    STATIC_P1 = {
        ("mid", 1): "https://t.me/ex_roll/1491",
        ("final", 1): "https://t.me/ex_roll/1493",
        ("mid", 2): "https://t.me/ex_roll/1495",
        ("final", 2): "https://t.me/ex_roll/1497",
    }
    
    b_map: dict[tuple[str, int, int, str], str] = {}
    for b in published_bundles:
        sm = str(b.get("scope_mode") or "excellence").lower()
        col = "ai" if ("ai" in sm or "ذكاء" in sm) else "excellence"
        y = int(b.get("academic_year") or 2)
        c = int(b.get("course") or 1)
        et = str(b.get("exam_type") or "mid").lower()
        u = str(b.get("post_url") or "").strip()
        if u:
            b_map[(col, y, c, et)] = u

    if ("excellence", 2, 1, "mid") not in b_map:
        b_map[("excellence", 2, 1, "mid")] = "https://t.me/ex_roll/1676"

    lines = [
        "📁 <b>بنك الملخصات (الميد والفاينل)</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    colleges = [
        ("excellence", "1- كلية التميز"),
        ("ai", "2- كلية الذكاء الاصطناعي"),
    ]

    for idx, (col_key, col_title) in enumerate(colleges):
        # إضافة خط فاصل صغير قبل الكلية الثانية
        if idx > 0:
            lines.append("──────────\n")

        lines.append(f"<b>{col_title}</b>\n")
        
        # المرحلة الأولى
        lines.append("<blockquote>🎓 <b>المرحلة الأولى</b></blockquote>")
        m1_c1_mid = f'<a href="{STATIC_P1[("mid", 1)]}">[ المد ]</a>'
        m1_c1_fin = f'<a href="{STATIC_P1[("final", 1)]}">[ الفاينل ]</a>'
        m1_c2_mid = f'<a href="{STATIC_P1[("mid", 2)]}">[ المد ]</a>'
        m1_c2_fin = f'<a href="{STATIC_P1[("final", 2)]}">[ الفاينل ]</a>'
        lines.append(f"• الكورس الأول: - {m1_c1_mid} • {m1_c1_fin}")
        lines.append(f"• الكورس الثاني: - {m1_c2_mid} • {m1_c2_fin}\n")

        # المرحلة الثانية
        lines.append("<blockquote>🎓 <b>المرحلة الثانية</b></blockquote>")
        m2_c1_mid_url = b_map.get((col_key, 2, 1, "mid"))
        m2_c1_fin_url = b_map.get((col_key, 2, 1, "final"))

        m2_c1_mid_str = f'<a href="{m2_c1_mid_url}">[ المد ]</a>' if m2_c1_mid_url else "<i>[ المد — مغلق 🔒 ]</i>"
        m2_c1_fin_str = f'<a href="{m2_c1_fin_url}">[ الفاينل ]</a>' if m2_c1_fin_url else "<i>[ الفاينل — مغلق 🔒 ]</i>"
        lines.append(f"• الكورس الأول: - {m2_c1_mid_str} • {m2_c1_fin_str}")

        m2_c2_mid_url = b_map.get((col_key, 2, 2, "mid"))
        m2_c2_fin_url = b_map.get((col_key, 2, 2, "final"))
        if m2_c2_mid_url or m2_c2_fin_url:
            m2_c2_mid_str = f'<a href="{m2_c2_mid_url}">[ المد ]</a>' if m2_c2_mid_url else "<i>[ المد — مغلق 🔒 ]</i>"
            m2_c2_fin_str = f'<a href="{m2_c2_fin_url}">[ الفاينل ]</a>' if m2_c2_fin_url else "<i>[ الفاينل — مغلق 🔒 ]</i>"
            lines.append(f"• الكورس الثاني: - {m2_c2_mid_str} • {m2_c2_fin_str}\n")
        else:
            lines.append("• الكورس الثاني: - <i>مغلق 🔒</i>\n")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("<blockquote>🔒 <b>المرحلة الثالثة — مغلق</b></blockquote>\n")
    lines.append("<blockquote>🔒 <b>المرحلة الرابعة — مغلقة</b></blockquote>")

    return "\n".join(lines).strip()


async def sync_exam_bank_post(bot, db_path: str) -> bool:
    """تحديث رسالة بنك الملخصات (1489) بالقناة تلقائياً."""
    try:
        from database import exam_hub as hub_db
        msg_id_str = await hub_db.get_hub_setting(db_path, "bank_message_id", "1489")
        chan_id_str = await hub_db.get_hub_setting(db_path, "bank_channel_id", "-1002919429244")
        if not msg_id_str or not chan_id_str:
            return False
        msg_id = int(msg_id_str)
        chan_target = int(chan_id_str) if (chan_id_str.startswith("-") and chan_id_str[1:].isdigit()) else chan_id_str

        bundles = await hub_db.get_all_published_bundles(db_path)
        text = render_unified_bank_post(bundles)

        await bot.edit_message_text(
            chat_id=chan_target,
            message_id=msg_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return True
    except Exception as e:
        print(f"Error syncing bank post: {e}")
        return False
