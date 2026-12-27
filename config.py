import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

env_candidates = [
    BASE_DIR / ".env",
    BASE_DIR.parent / ".env",
    Path.cwd() / ".env",
]

for env_file in env_candidates:
    if env_file.is_file():
        load_dotenv(dotenv_path=env_file)
        break
else:
    load_dotenv()


def parse_channel_id(raw_val: str | int | None) -> str | int:
    if not raw_val:
        return ""
    if isinstance(raw_val, int):
        return raw_val

    cleaned = str(raw_val).strip()
    if (cleaned.startswith("-") and cleaned[1:].isdigit()) or cleaned.isdigit():
        try:
            return int(cleaned)
        except ValueError:
            pass
    return cleaned


def clean_username(username_val: str | None) -> str | None:
    if not username_val:
        return None
    cleaned = str(username_val).strip().lstrip("@")
    return cleaned if cleaned else None


def resolve_database_path(raw_path: str) -> str:
    cleaned = (raw_path or "data/library.db").strip()
    if not cleaned:
        cleaned = "data/library.db"
    if cleaned == ":memory:" or cleaned.startswith("file:"):
        return cleaned
    path_obj = Path(cleaned)
    if not path_obj.is_absolute():
        path_obj = (BASE_DIR / path_obj).resolve()
    return str(path_obj)


@dataclass
class Config:
    bot_token: str
    main_channel_id: str | int
    main_channel_username: str | None
    index_channel_id: str | int
    index_channel_username: str | None
    owner_id: int
    admin_ids: list[int] = field(default_factory=list)
    database_path: str = "data/library.db"
    channel_id: str | int = ""
    channel_username: str | None = None
    classroom_review_chat_id: str | int | None = None

    @property
    def super_admin_id(self) -> int:
        return self.owner_id

    @property
    def admin_ids_set(self) -> set[int]:
        return set(self.admin_ids)


def load_config() -> Config:
    bot_token = os.getenv("BOT_TOKEN", "").strip()

    main_ch_raw = (os.getenv("MAIN_CHANNEL_ID") or os.getenv("CHANNEL_ID", "")).strip()
    main_channel_username = clean_username(
        os.getenv("MAIN_CHANNEL_USERNAME") or os.getenv("CHANNEL_USERNAME")
    )

    index_ch_raw = (os.getenv("INDEX_CHANNEL_ID") or main_ch_raw).strip()
    index_channel_username = clean_username(os.getenv("INDEX_CHANNEL_USERNAME")) or main_channel_username

    owner_id_raw = (
        os.getenv("OWNER_ID")
        or os.getenv("SUPER_ADMIN_ID")
        or ""
    ).strip()

    admin_ids_raw = (
        os.getenv("ADMIN_IDS")
        or os.getenv("ADMIN_ID")
        or owner_id_raw
    ).strip()

    database_path = resolve_database_path(os.getenv("DATABASE_PATH", "data/library.db"))
    classroom_review_raw = os.getenv("CLASSROOM_REVIEW_CHAT_ID", "").strip()
    classroom_review_chat_id: str | int | None = (
        parse_channel_id(classroom_review_raw) if classroom_review_raw else None
    )

    errors: list[str] = []

    if not bot_token:
        errors.append("BOT_TOKEN is missing or empty in .env")

    if not main_ch_raw:
        errors.append("MAIN_CHANNEL_ID (or CHANNEL_ID) is missing or empty in .env")

    main_channel_id = parse_channel_id(main_ch_raw) if main_ch_raw else ""
    index_channel_id = parse_channel_id(index_ch_raw) if index_ch_raw else main_channel_id

    owner_id = 0
    if not owner_id_raw:
        errors.append("OWNER_ID (or SUPER_ADMIN_ID) is missing or empty in .env")
    else:
        try:
            owner_id = int(owner_id_raw)
            if owner_id <= 0:
                errors.append("OWNER_ID must be a positive integer.")
        except (TypeError, ValueError):
            errors.append("OWNER_ID must be a valid integer.")

    if not admin_ids_raw:
        errors.append("ADMIN_IDS is missing or empty in .env")

    admin_ids_list: list[int] = []
    if admin_ids_raw:
        # يدعم الفصل بالفواصل، المسافات، الفاصلة المنقوطة، أو الأسطر الجديدة
        tokens = re.split(r"[,\s;]+", admin_ids_raw)
        for part in tokens:
            cleaned = part.strip()
            if not cleaned:
                continue
            try:
                val = int(cleaned)
                if val not in admin_ids_list:
                    admin_ids_list.append(val)
            except ValueError:
                errors.append(f"Invalid Admin ID format: '{cleaned}'. Must be an integer.")

    if not admin_ids_list and not errors:
        errors.append("At least one valid integer ADMIN_ID must be provided.")

    if owner_id and owner_id not in admin_ids_list:
        admin_ids_list.insert(0, owner_id)

    if errors:
        print("Configuration Error:", file=sys.stderr)
        for err in errors:
            print(f" - {err}", file=sys.stderr)
        sys.exit(1)

    if database_path != ":memory:" and not database_path.startswith("file:"):
        db_parent = Path(database_path).parent
        if db_parent and not db_parent.exists():
            try:
                db_parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

    return Config(
        bot_token=bot_token,
        main_channel_id=main_channel_id,
        main_channel_username=main_channel_username,
        index_channel_id=index_channel_id,
        index_channel_username=index_channel_username,
        owner_id=owner_id,
        admin_ids=admin_ids_list,
        database_path=database_path,
        channel_id=main_channel_id,
        channel_username=main_channel_username,
        classroom_review_chat_id=classroom_review_chat_id,
    )


config = load_config()


def is_admin(user_id: int | str | None) -> bool:
    if user_id is None:
        return False
    try:
        return int(user_id) in config.admin_ids_set
    except (ValueError, TypeError):
        return False


def is_owner(user_id: int | str | None) -> bool:
    if user_id is None:
        return False
    try:
        return int(user_id) == int(config.owner_id)
    except (ValueError, TypeError):
        return False
