import asyncio
import hashlib
import json
import re
from pathlib import Path

from .connections import get_db

_schema_lock = asyncio.Lock()
_ready = set()

EXTRA_COLUMNS = {
    'variant_key': "TEXT NOT NULL DEFAULT ''",
    'number_end': 'INTEGER NOT NULL DEFAULT 0',
    'part_number': 'INTEGER NOT NULL DEFAULT 0',
    'attachment': "TEXT NOT NULL DEFAULT ''",
    'source_channel': "TEXT NOT NULL DEFAULT ''",
    'source_message_id': 'INTEGER NOT NULL DEFAULT 0',
}


async def _rows(conn, sql, args=()):
    async with conn.execute(
        sql,
        args,
    ) as cursor:
        return [
            dict(row)
            for row in await cursor.fetchall()
        ]


async def ensure_academic_schema(db_path):
    path = Path(db_path)

    key = (
        str(path.resolve()),
        path.stat().st_ino,
    )

    if key in _ready:
        return

    async with _schema_lock:
        if key in _ready:
            return

        async with get_db(db_path) as conn:
            await conn.execute(
                'PRAGMA foreign_keys=OFF'
            )

            await conn.execute(
                'BEGIN IMMEDIATE'
            )

            before_fk = {
                tuple(row.values())
                for row in await _rows(
                    conn,
                    'PRAGMA foreign_key_check',
                )
            }

            columns = {
                row['name']
                for row in await _rows(
                    conn,
                    'PRAGMA table_info(lectures)',
                )
            }

            required_columns = {
                'id',
                'subject_id',
                'content_kind',
                'item_number',
                'post_url',
            }

            if not required_columns <= columns:
                raise RuntimeError(
                    'جدول lectures لا يطابق '
                    'مخطط المشروع المرفق.'
                )

            for name, definition in (
                EXTRA_COLUMNS.items()
            ):
                if name not in columns:
                    await conn.execute(
                        f'ALTER TABLE lectures '
                        f'ADD COLUMN {name} '
                        f'{definition}'
                    )

            schema_rows = await _rows(
                conn,
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' "
                "AND name='lectures'",
            )

            schema = schema_rows[0]['sql']

            pattern = (
                r'UNIQUE\s*\('
                r'\s*subject_id\s*,'
                r'\s*content_kind\s*,'
                r'\s*item_number\s*'
                r'\)'
            )

            new_schema, changed = re.subn(
                pattern,
                'UNIQUE('
                'subject_id, '
                'content_kind, '
                'item_number, '
                'variant_key'
                ')',
                schema,
                flags=re.I,
            )

            if changed:
                dependencies = await _rows(
                    conn,
                    "SELECT sql "
                    "FROM sqlite_master "
                    "WHERE tbl_name='lectures' "
                    "AND type IN "
                    "('index','trigger') "
                    "AND sql IS NOT NULL",
                )

                sequence = await _rows(
                    conn,
                    "SELECT seq "
                    "FROM sqlite_sequence "
                    "WHERE name='lectures'",
                )

                create_sql = re.sub(
                    r'CREATE TABLE\s+'
                    r'(?:IF NOT EXISTS\s+)?'
                    r'[\"`\[]?lectures[\"`\]]?',
                    'CREATE TABLE '
                    'lectures_phase3_new',
                    new_schema,
                    count=1,
                    flags=re.I,
                )

                await conn.execute(create_sql)

                names = [
                    row['name']
                    for row in await _rows(
                        conn,
                        'PRAGMA table_info(lectures)',
                    )
                ]

                fields = ','.join(
                    '"'
                    + name.replace('"', '""')
                    + '"'
                    for name in names
                )

                await conn.execute(
                    f'INSERT INTO '
                    f'lectures_phase3_new'
                    f'({fields}) '
                    f'SELECT {fields} '
                    f'FROM lectures'
                )

                await conn.execute(
                    'DROP TABLE lectures'
                )

                await conn.execute(
                    'ALTER TABLE '
                    'lectures_phase3_new '
                    'RENAME TO lectures'
                )

                for dependency in dependencies:
                    await conn.execute(
                        dependency['sql']
                    )

                if sequence:
                    await conn.execute(
                        "UPDATE sqlite_sequence "
                        "SET seq=MAX(seq,?) "
                        "WHERE name='lectures'",
                        (sequence[0]['seq'],),
                    )

            await conn.execute(
                'CREATE UNIQUE INDEX '
                'IF NOT EXISTS '
                'idx_lecture_variant '
                'ON lectures('
                'subject_id,'
                'content_kind,'
                'item_number,'
                'variant_key'
                ')'
            )

            await conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS
                academic_import_review (
                    id INTEGER
                        PRIMARY KEY AUTOINCREMENT,
                    admin_id INTEGER NOT NULL,
                    department_id INTEGER NOT NULL,
                    academic_year INTEGER NOT NULL,
                    course INTEGER NOT NULL,
                    raw_text TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    fingerprint TEXT
                        NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                        DEFAULT CURRENT_TIMESTAMP
                )
                '''
            )

            await conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS
                academic_import_runs (
                    source_key TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                        DEFAULT CURRENT_TIMESTAMP
                )
                '''
            )

            after_fk = {
                tuple(row.values())
                for row in await _rows(
                    conn,
                    'PRAGMA foreign_key_check',
                )
            }

            if after_fk - before_fk:
                raise RuntimeError(
                    'أُلغي الترحيل لظهور خلل '
                    'جديد في العلاقات بين الجداول.'
                )

            await conn.commit()

            await conn.execute(
                'PRAGMA foreign_keys=ON'
            )

        _ready.add(key)


def extract_message_id_from_url(
    telegram_url,
):
    match = re.search(
        r'/(\d+)(?:\?[^/\s]*)?/?$',
        telegram_url.strip(),
    )

    return (
        int(match[1])
        if match
        else 0
    )


async def get_next_item_number(
    db_path,
    subject_id,
    content_kind,
):
    await ensure_academic_schema(db_path)

    if content_kind == 'guide':
        return 1

    async with get_db(db_path) as conn:
        records = await _rows(
            conn,
            '''
            SELECT item_number,number_end
            FROM lectures
            WHERE subject_id=?
              AND content_kind=?
            ORDER BY item_number
            ''',
            (
                subject_id,
                content_kind,
            ),
        )

    candidate = 1

    for row in records:
        start = row['item_number']
        end = max(
            row['item_number'],
            row['number_end'],
        )

        if start <= candidate <= end:
            candidate = end + 1

    return candidate


async def get_lecture_by_kind_and_num(
    db_path,
    subject_id,
    content_kind,
    item_number,
):
    await ensure_academic_schema(db_path)

    async with get_db(db_path) as conn:
        rows = await _rows(
            conn,
            '''
            SELECT *
            FROM lectures
            WHERE subject_id=?
              AND content_kind=?
              AND item_number=?
              AND part_number=0
              AND attachment=''
              AND number_end IN (
                  0,
                  item_number
              )
            ORDER BY
                (variant_key='') DESC,
                id
            LIMIT 1
            ''',
            (
                subject_id,
                content_kind,
                item_number,
            ),
        )

        return (
            rows[0]
            if rows
            else None
        )


async def _register(
    conn,
    lecture_id,
    url,
    content_type,
    message_id,
):
    match = re.search(
        r't\.me/'
        r'(?:c/(\d+)|'
        r'([A-Za-z0-9_]+))',
        url,
    )

    if not match or not message_id:
        return

    if match[1]:
        channel = '-100' + match[1]
    else:
        channel = '@' + match[2]

    await conn.execute(
        '''
        INSERT INTO message_registry(
            entity_type,
            entity_id,
            channel_id,
            message_id,
            message_type
        )
        VALUES (
            'lecture',
            ?,
            ?,
            ?,
            ?
        )
        ON CONFLICT(
            entity_type,
            entity_id,
            channel_id,
            message_id
        )
        DO UPDATE SET
            message_type=excluded.message_type
        ''',
        (
            lecture_id,
            channel,
            message_id,
            content_type,
        ),
    )


async def add_or_replace_lecture(
    db_path,
    subject_id,
    content_kind,
    item_number,
    file_id,
    content_type,
    message_id,
    post_url,
    title='',
    custom_prefix=None,
    custom_symbol=None,
    symbol_scope='both',
    link_style=None,
):
    await ensure_academic_schema(db_path)

    async with get_db(db_path) as conn:
        await conn.execute(
            'BEGIN IMMEDIATE'
        )

        await conn.execute(
            '''
            INSERT INTO lectures (
                subject_id,
                content_kind,
                item_number,
                title,
                file_id,
                content_type,
                message_id,
                post_url,
                custom_prefix,
                custom_symbol,
                symbol_scope,
                link_style,
                variant_key
            )
            VALUES (
                ?,?,?,?,?,?,?,?,?,?,?,?,''
            )
            ON CONFLICT (
                subject_id,
                content_kind,
                item_number,
                variant_key
            )
            DO UPDATE SET
                title=excluded.title,
                file_id=excluded.file_id,
                content_type=excluded.content_type,
                message_id=excluded.message_id,
                post_url=excluded.post_url,
                custom_prefix=
                    excluded.custom_prefix,
                custom_symbol=
                    excluded.custom_symbol,
                symbol_scope=
                    excluded.symbol_scope,
                link_style=
                    excluded.link_style
            ''',
            (
                subject_id,
                content_kind,
                item_number,
                title.strip(),
                file_id.strip(),
                content_type,
                message_id,
                post_url.strip(),
                custom_prefix,
                custom_symbol,
                symbol_scope,
                link_style,
            ),
        )

        rows = await _rows(
            conn,
            '''
            SELECT id
            FROM lectures
            WHERE subject_id=?
              AND content_kind=?
              AND item_number=?
              AND variant_key=''
            ''',
            (
                subject_id,
                content_kind,
                item_number,
            ),
        )

        lecture_id = rows[0]['id']

        await conn.execute(
            '''
            DELETE FROM message_registry
            WHERE entity_type='lecture'
              AND entity_id=?
            ''',
            (lecture_id,),
        )

        await _register(
            conn,
            lecture_id,
            post_url,
            content_type,
            message_id,
        )

        await conn.commit()

        return lecture_id


async def add_legacy_lecture(
    db_path,
    subject_id,
    content_kind,
    item_number,
    post_url,
    title='',
    custom_prefix=None,
    custom_symbol=None,
):
    from bot.services.import_engine.import_parser import (
        ParsedImportItem,
        post_meta,
    )

    meta = post_meta(post_url)

    if not meta:
        raise ValueError(
            'رابط المنشور غير صالح.'
        )

    item = ParsedImportItem(
        '',
        content_kind,
        item_number,
        meta[0],
        title=title,
        number_end=item_number,
        channel_id=meta[1],
        message_id=meta[2],
    )

    await ensure_academic_schema(db_path)

    async with get_db(db_path) as conn:
        await conn.execute(
            'BEGIN IMMEDIATE'
        )

        lecture_id, added = (
            await _save_import_item(
                conn,
                subject_id,
                item,
            )
        )

        if (
            added
            and (
                custom_prefix is not None
                or custom_symbol is not None
            )
        ):
            await conn.execute(
                '''
                UPDATE lectures
                SET custom_prefix=?,
                    custom_symbol=?
                WHERE id=?
                ''',
                (
                    custom_prefix,
                    custom_symbol,
                    lecture_id,
                ),
            )

        await conn.commit()

        return lecture_id


async def _save_import_item(
    conn,
    subject_id,
    item,
):
    from bot.services.import_engine.import_parser import (
        post_meta,
    )

    meta = post_meta(item.url)

    if not meta:
        raise ValueError(
            'رابط المنشور غير صالح.'
        )

    key = (
        'import:'
        + hashlib.sha256(
            meta[3].encode()
        ).hexdigest()
    )

    candidates = await _rows(
        conn,
        '''
        SELECT *
        FROM lectures
        WHERE subject_id=?
          AND (
              variant_key=?
              OR (
                  post_url=?
                  AND content_type='legacy'
              )
          )
        ORDER BY
            (
                content_kind=?
                AND item_number=?
            ) DESC,
            id
        ''',
        (
            subject_id,
            key,
            item.url,
            item.content_kind,
            item.item_number,
        ),
    )

    if candidates:
        existing = candidates[0]

        if (
            item.content_kind != 'lecture'
            or existing['content_kind']
            == 'lecture'
        ):
            kind = item.content_kind
        else:
            kind = existing['content_kind']

        if item.item_number > 0:
            number = item.item_number
            number_end = item.number_end
        else:
            number = existing['item_number']
            number_end = existing[
                'number_end'
            ]

        if item.part_number > 0:
            part = item.part_number
        else:
            part = existing['part_number']

        attachment = (
            item.attachment
            or existing['attachment']
        )

        title = (
            item.title
            or existing['title']
        )

        conflict = await _rows(
            conn,
            '''
            SELECT id
            FROM lectures
            WHERE id<>?
              AND subject_id=?
              AND content_kind=?
              AND item_number=?
              AND variant_key=?
            LIMIT 1
            ''',
            (
                existing['id'],
                subject_id,
                kind,
                number,
                existing['variant_key'],
            ),
        )

        if conflict:
            return (
                conflict[0]['id'],
                False,
            )

        await conn.execute(
            '''
            UPDATE lectures
            SET content_kind=?,
                item_number=?,
                number_end=?,
                part_number=?,
                attachment=?,
                title=?,
                source_channel=?,
                source_message_id=?,
                file_id=CASE
                    WHEN ?<>'' THEN ?
                    ELSE file_id
                END
            WHERE id=?
            ''',
            (
                kind,
                number,
                number_end,
                part,
                attachment,
                title,
                meta[1],
                meta[2],
                item.file_id,
                item.file_id,
                existing['id'],
            ),
        )

        return existing['id'], False

    cursor = await conn.execute(
        '''
        INSERT INTO lectures (
            subject_id,
            content_kind,
            item_number,
            number_end,
            part_number,
            attachment,
            variant_key,
            title,
            file_id,
            content_type,
            message_id,
            post_url,
            source_channel,
            source_message_id
        )
        VALUES (
            ?,?,?,?,?,?,?,?,?,
            'legacy',
            0,
            ?,?,?
        )
        ''',
        (
            subject_id,
            item.content_kind,
            item.item_number,
            item.number_end,
            item.part_number,
            item.attachment,
            key,
            item.title,
            item.file_id or 'LEGACY_LINK',
            meta[0],
            meta[1],
            meta[2],
        ),
    )

    await _register(
        conn,
        cursor.lastrowid,
        meta[0],
        'legacy',
        meta[2],
    )

    return cursor.lastrowid, True


async def save_import_batch(
    db_path,
    parsed,
    department_id,
    academic_year,
    course,
    admin_id=0,
    source_key='',
):
    await ensure_academic_schema(db_path)

    report = {
        'added': 0,
        'duplicates': 0,
        'review': 0,
        'unnumbered': 0,
        'subject_ids': [],
        'errors': list(parsed.errors),
    }

    async with get_db(db_path) as conn:
        await conn.execute(
            'BEGIN IMMEDIATE'
        )

        if source_key:
            prior = await _rows(
                conn,
                '''
                SELECT result_json
                FROM academic_import_runs
                WHERE source_key=?
                ''',
                (source_key,),
            )

            if prior:
                result = json.loads(
                    prior[0]['result_json']
                )

                result['replayed'] = True
                return result

        departments = await _rows(
            conn,
            '''
            SELECT id
            FROM departments
            WHERE id=?
            ''',
            (department_id,),
        )

        if not departments:
            raise ValueError(
                'القسم المحدد غير موجود.'
            )

        unresolved = list(
            parsed.unresolved
        )

        for item in parsed.items:
            await conn.execute(
                'SAVEPOINT import_item'
            )

            try:
                name = item.subject_name.strip()

                if not name:
                    raise ValueError(
                        'اسم المادة غير محدد.'
                    )

                await conn.execute(
                    '''
                    INSERT OR IGNORE INTO subjects(
                        department_id,
                        academic_year,
                        course,
                        name
                    )
                    VALUES (?,?,?,?)
                    ''',
                    (
                        department_id,
                        academic_year,
                        course,
                        name,
                    ),
                )

                subjects = await _rows(
                    conn,
                    '''
                    SELECT id
                    FROM subjects
                    WHERE department_id=?
                      AND academic_year=?
                      AND course=?
                      AND name=? COLLATE NOCASE
                    ''',
                    (
                        department_id,
                        academic_year,
                        course,
                        name,
                    ),
                )

                subject_id = subjects[0]['id']

                _, added = (
                    await _save_import_item(
                        conn,
                        subject_id,
                        item,
                    )
                )

                if added:
                    report['added'] += 1
                else:
                    report['duplicates'] += 1

                if (
                    added
                    and item.item_number == 0
                ):
                    report['unnumbered'] += 1

                if (
                    subject_id
                    not in report['subject_ids']
                ):
                    report[
                        'subject_ids'
                    ].append(subject_id)

                await conn.execute(
                    'RELEASE import_item'
                )

            except Exception as error:
                await conn.execute(
                    'ROLLBACK TO import_item'
                )

                await conn.execute(
                    'RELEASE import_item'
                )

                unresolved.append(
                    {
                        'raw': item.raw_line,
                        'url': item.url,
                        'reason': str(error),
                    }
                )

                report['errors'].append(
                    str(error)
                )

        for entry in unresolved:
            args = (
                admin_id,
                department_id,
                academic_year,
                course,
                entry['raw'],
                entry['url'],
                entry['reason'],
            )

            fingerprint = hashlib.sha256(
                json.dumps(
                    args,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()

            await conn.execute(
                '''
                INSERT OR IGNORE INTO
                academic_import_review (
                    admin_id,
                    department_id,
                    academic_year,
                    course,
                    raw_text,
                    post_url,
                    reason,
                    fingerprint
                )
                VALUES (?,?,?,?,?,?,?,?)
                ''',
                (
                    *args,
                    fingerprint,
                ),
            )

            report['review'] += 1

        if source_key:
            await conn.execute(
                '''
                INSERT INTO
                academic_import_runs(
                    source_key,
                    result_json
                )
                VALUES (?,?)
                ''',
                (
                    source_key,
                    json.dumps(
                        report,
                        ensure_ascii=False,
                    ),
                ),
            )

        await conn.commit()

    return report


async def get_lectures_for_subject(
    db_path,
    subject_id,
):
    await ensure_academic_schema(db_path)

    async with get_db(db_path) as conn:
        return await _rows(
            conn,
            '''
            SELECT *
            FROM lectures
            WHERE subject_id=?
            ORDER BY
                CASE content_kind
                    WHEN 'guide' THEN 1
                    WHEN 'lecture' THEN 2
                    WHEN 'lab' THEN 3
                    WHEN 'summary' THEN 4
                    WHEN 'lab_summary' THEN 5
                        ELSE 6
                END,
                (item_number=0),
                item_number,
                part_number,
                id
            ''',
            (subject_id,),
        )


async def count_lectures_by_subject(
    db_path,
    subject_id,
):
    async with get_db(db_path) as conn:
        rows = await _rows(
            conn,
            '''
            SELECT COUNT(*) AS number
            FROM lectures
            WHERE subject_id=?
            ''',
            (subject_id,),
        )

        return rows[0]['number']


async def get_lecture_by_id(
    db_path,
    lecture_id,
):
    await ensure_academic_schema(db_path)

    async with get_db(db_path) as conn:
        rows = await _rows(
            conn,
            '''
            SELECT
                lectures.*,
                subjects.name AS subject_name,
                subjects.academic_year,
                subjects.course,
                subjects.department_id,
                subjects.index_message_id,
                departments.name
                    AS department_name
            FROM lectures
            JOIN subjects
              ON subjects.id=
                 lectures.subject_id
            JOIN departments
              ON departments.id=
                 subjects.department_id
            WHERE lectures.id=?
            ''',
            (lecture_id,),
        )

        return (
            rows[0]
            if rows
            else None
        )


async def delete_lecture(
    db_path,
    lecture_id,
):
    record = await get_lecture_by_id(
        db_path,
        lecture_id,
    )

    if not record:
        return None

    async with get_db(db_path) as conn:
        await conn.execute(
            '''
            DELETE FROM message_registry
            WHERE entity_type='lecture'
              AND entity_id=?
            ''',
            (lecture_id,),
        )

        await conn.execute(
            '''
            DELETE FROM pinned_messages
            WHERE target_type='lecture'
              AND target_id=?
            ''',
            (lecture_id,),
        )

        await conn.execute(
            '''
            DELETE FROM lectures
            WHERE id=?
            ''',
            (lecture_id,),
        )

        await conn.commit()

    return record


async def update_lecture_num(
    db_path,
    lecture_id,
    item_number,
):
    if item_number <= 0:
        return False

    await ensure_academic_schema(db_path)

    try:
        async with get_db(db_path) as conn:
            cursor = await conn.execute(
                '''
                UPDATE lectures
                SET number_end=
                        ? + MAX(
                            number_end-item_number,
                            0
                        ),
                    item_number=?
                WHERE id=?
                ''',
                (
                    item_number,
                    item_number,
                    lecture_id,
                ),
            )

            await conn.commit()

            return cursor.rowcount > 0

    except Exception:
        return False


async def update_lecture_visuals(
    db_path,
    lecture_id,
    custom_prefix=None,
    custom_symbol=None,
    symbol_scope=None,
    link_style=None,
):
    values = {
        key: value
        for key, value in {
            'custom_prefix': custom_prefix,
            'custom_symbol': custom_symbol,
            'symbol_scope': symbol_scope,
            'link_style': link_style,
        }.items()
        if value is not None
    }

    return await _update_fields(
        db_path,
        lecture_id,
        values,
    )


async def _update_fields(
    db_path,
    lecture_id,
    values,
):
    if not values:
        return False

    async with get_db(db_path) as conn:
        assignments = ','.join(
            f'{key}=?'
            for key in values
        )

        cursor = await conn.execute(
            'UPDATE lectures SET '
            + assignments
            + ' WHERE id=?',
            (
                *values.values(),
                lecture_id,
            ),
        )

        await conn.commit()

        return cursor.rowcount > 0


async def update_lecture_media(
    db_path,
    lecture_id,
    file_id,
    content_type,
):
    return await _update_fields(
        db_path,
        lecture_id,
        {
            'file_id': file_id.strip(),
            'content_type': (
                content_type.strip()
            ),
        },
    )


async def update_lecture_title(
    db_path,
    lecture_id,
    new_title,
):
    return await _update_fields(
        db_path,
        lecture_id,
        {
            'title': new_title.strip(),
        },
    )


async def update_lecture_symbol(
    db_path,
    lecture_id,
    symbol,
    scope='both',
):
    return await _update_fields(
        db_path,
        lecture_id,
        {
            'custom_symbol': (
                symbol.strip()
                if symbol
                else None
            ),
            'symbol_scope': scope,
        },
    )