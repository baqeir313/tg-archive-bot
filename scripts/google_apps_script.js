/**
 * ============================================================================
 * Google Classroom -> Telegram Review Group Sync (Google Apps Script)
 * ============================================================================
 *
 * التعليمات السريعة للتشغيل في https://script.google.com :
 * 1. أنشئ مشروع Apps Script جديداً والصق هذا الملف كاملاً داخل Code.gs.
 * 2. من القائمة اليسرى اضغط (Services +) وأضف الخدمتين:
 *    - Google Classroom API  (المعرّف: Classroom)
 *    - Drive API             (اختياري؛ السكربت يستخدم DriveApp المدمج)
 * 3. اضبط الإعدادات السرّية من:
 *    Project Settings (⚙️) -> Script Properties -> Add script property:
 *      - BOT_TOKEN       : توكن بوت التليجرام
 *      - REVIEW_CHAT_ID  : معرّف كروب المراجعة (مثل -100xxxxxxxxxx)
 *    (أو راجع دالة setupConfig() أدناه).
 * 4. شغّل دالة seedExistingFiles() مرة واحدة فقط لتسجيل الملفات القديمة كـ seen_
 *    ومنع إغراق الكروب عند أول تشغيل.
 * 5. شغّل دالة testSendLatestOne() لاختبار إرسال أحدث ملف واحد فقط إلى كروب المراجعة.
 * 6. من Triggers (⏰) أضف مشغّلاً زمنياً (Time-driven) كل 10 أو 15 دقيقة
 *    للدالة: syncClassroomToTelegram
 *
 * ملاحظة أمنية: لا تكتب BOT_TOKEN أو REVIEW_CHAT_ID داخل الكود أبداً.
 * ============================================================================
 */

// ----------------------------------------------------------------------------
// 1. الثوابت وخريطة المواد (المرحلة الثانية — الكورس الأول — نظم المعلومات التطبيقية)
// ----------------------------------------------------------------------------

const MAX_FILES_PER_RUN = 5;
const MAX_ATTEMPTS_PER_RUN = 10;
const SEND_DELAY_MS = 1200;
const MAX_FILE_BYTES = 45 * 1024 * 1024; // 45 MB
const MAX_CAPTION_LEN = 940; // أقل من 950 حرفاً
const TELEGRAM_MAX_CAPTION_LEN = 1024; // الحد الأقصى الصارم لتيليجرام (UTF-16 code units)
const MAX_CALLBACK_BYTES = 64;
const SEEN_KEY_PREFIX = 'seen_';
const FAIL_KEY_PREFIX = 'fail_';
const LOCK_TIMEOUT_MS = 30000;
const MAX_SHORTCUT_DEPTH = 3;
const MAX_429_RETRIES_PER_REQUEST = 2;
const MAX_RETRY_AFTER_SEC = 30;
const FAIL_BASE_BACKOFF_SEC = 300; // 5 دقائق
const FAIL_MAX_BACKOFF_SEC = 6 * 3600; // 6 ساعات
const MAX_SEEN_KEYS = 3000;
const PRUNE_TARGET_KEYS = 2500;
const MAX_PROPS_BYTES = 400 * 1024; // حد أمان أقل من حصة 500KB في Apps Script
const PRUNE_TARGET_BYTES = 340 * 1024;

const COURSE_SUBJECT_MAP = Object.freeze({
  '887584999493': Object.freeze({ subjectId: 440, name: 'Data Structures' }),
  '888935965681': Object.freeze({ subjectId: 442, name: 'Mathematics II' }),
  '886356290468': Object.freeze({ subjectId: 443, name: 'Princ. of Applied Info Sys' }),
  '889606777378': Object.freeze({ subjectId: 444, name: 'Entrepreneurship' }),
  '888448612902': Object.freeze({ subjectId: 445, name: 'Baath Regime Crimes in Iraq' }),
  '892865895993': Object.freeze({ subjectId: 458, name: 'Computer ||' }),
});

const KIND_LABELS = Object.freeze({
  l: '📘 محاضرة نظري',
  b: '🧪 عملي / مختبر',
  s: '📝 ملخص نظري',
  ls: '🧪 ملخص عملي',
  g: '📚 مصدر / كتاب',
});

const GOOGLE_MIME_SLIDES = 'application/vnd.google-apps.presentation';
const GOOGLE_MIME_DOCS = 'application/vnd.google-apps.document';
const GOOGLE_MIME_SHEETS = 'application/vnd.google-apps.spreadsheet';
const GOOGLE_MIME_SHORTCUT = 'application/vnd.google-apps.shortcut';

const SPREADSHEET_MIMES = Object.freeze([
  GOOGLE_MIME_SHEETS,
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  'application/vnd.ms-excel',
  'text/csv',
  'application/csv',
  'application/vnd.oasis.opendocument.spreadsheet',
]);

const SPREADSHEET_EXT_RE = /\.(xlsx|xls|csv|ods)$/i;

const ARABIC_GRADE_KEYWORDS = Object.freeze([
  'سعي',
  'درجات',
  'درجة',
  'درجه',
  'نتائج',
  'حضور',
  'غياب',
  'كويز',
  'تقييم',
]);

const ENGLISH_GRADE_KEYWORDS_RE =
  /(^|[^a-z])(grades|grade|scores|score|attendance|marks|results|roster)($|[^a-z])/i;

// ----------------------------------------------------------------------------
// 2. دالة الإعداد والتحقق من Script Properties
// ----------------------------------------------------------------------------

/**
 * دالة إرشادية للتحقق من إعدادات المشروع في Script Properties.
 *
 * الطريقة الموصى بها (بدون كتابة أي أسرار داخل الكود):
 *   1. افتح Project Settings (أيقونة الترس ⚙️ في القائمة اليسرى).
 *   2. انزل إلى قسم Script Properties واضغط Edit script properties.
 *   3. أضف المفتاحين التاليين:
 *      - BOT_TOKEN       : توكن البوت من @BotFather
 *      - REVIEW_CHAT_ID  : معرّف كروب المراجعة (مثلاً -1001234567890)
 *   4. اضغط Save script properties ثم شغّل setupConfig() للتحقق من قراءتهما.
 */
function setupConfig() {
  const props = PropertiesService.getScriptProperties();
  const botToken = (props.getProperty('BOT_TOKEN') || '').trim();
  const reviewChatId = (props.getProperty('REVIEW_CHAT_ID') || '').trim();

  if (!botToken || !reviewChatId) {
    Logger.log(
      '⚠️ الإعدادات غير مكتملة!\n' +
      'انتقل إلى Project Settings -> Script Properties وأضف:\n' +
      '  - BOT_TOKEN\n' +
      '  - REVIEW_CHAT_ID\n' +
      'ثم أعد تشغيل setupConfig() للتحقق.'
    );
    return { configured: false, hasBotToken: Boolean(botToken), hasReviewChatId: Boolean(reviewChatId) };
  }

  Logger.log('✅ الإعدادات مضبوطة بنجاح (BOT_TOKEN و REVIEW_CHAT_ID موجودان في Script Properties).');
  return { configured: true, hasBotToken: true, hasReviewChatId: true };
}

/**
 * قراءة الإعدادات السرّية من Script Properties مع التحقق من وجودها.
 * @returns {{ botToken: string, reviewChatId: string }}
 */
function getRuntimeConfig_() {
  const props = PropertiesService.getScriptProperties();
  const botToken = (props.getProperty('BOT_TOKEN') || '').trim();
  const reviewChatId = (props.getProperty('REVIEW_CHAT_ID') || '').trim();

  if (!botToken || /\s/.test(botToken)) {
    throw new Error('BOT_TOKEN غير مضبوط أو غير صالح في Script Properties. راجع دالة setupConfig().');
  }
  if (!reviewChatId) {
    throw new Error('REVIEW_CHAT_ID غير مضبوط في Script Properties. راجع دالة setupConfig().');
  }
  return { botToken: botToken, reviewChatId: reviewChatId };
}

// ----------------------------------------------------------------------------
// 3. دوال التشغيل الرئيسية الثلاث
// ----------------------------------------------------------------------------

/**
 * الدالة الرئيسية التي تُربط بـ Time-Driven Trigger (كل 10 أو 15 دقيقة).
 * تفحص جميع الصفوف الستة وتُرسل بحد أقصى MAX_FILES_PER_RUN ملفات جديدة لكل تشغيل.
 */
function syncClassroomToTelegram() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(LOCK_TIMEOUT_MS)) {
    Logger.log('⏳ يوجد تشغيل آخر قيد التنفيذ حالياً؛ تم تخطي هذه الدورة لمنع التداخل.');
    return;
  }

  try {
    const cfg = getRuntimeConfig_();
    const props = PropertiesService.getScriptProperties();
    const allProps = props.getProperties() || {};
    const allItems = collectAllClassroomDriveFiles_();

    // ترتيب تصاعدي حسب وقت الإنشاء/التحديث لإرسال المحاضرات بالترتيب الزمني
    allItems.sort(function (a, b) {
      return a.timestampMs - b.timestampMs;
    });

    const unseen = [];
    for (let i = 0; i < allItems.length; i++) {
      const item = allItems[i];
      if (!isFileSeen_(allProps, item.driveFileId)) {
        unseen.push(item);
      }
    }

    if (unseen.length === 0) {
      pruneOldPropertiesIfNeeded_(props, allProps);
      Logger.log('✅ لا توجد ملفات جديدة في Google Classroom.');
      return;
    }

    Logger.log('📦 تم العثور على %s ملف(ات) جديد(ة). سيتم إرسال حتى %s في هذه الدورة (حد المحاولات: %s).', unseen.length, MAX_FILES_PER_RUN, MAX_ATTEMPTS_PER_RUN);

    let sentCount = 0;
    let failedCount = 0;
    let attempts = 0;
    let skippedBackoff = 0;
    const nowSec = Math.floor(Date.now() / 1000);

    for (let i = 0; i < unseen.length && sentCount < MAX_FILES_PER_RUN && attempts < MAX_ATTEMPTS_PER_RUN; i++) {
      const item = unseen[i];
      if (isInFailureBackoff_(allProps, item.driveFileId, nowSec)) {
        skippedBackoff++;
        continue;
      }

      if (attempts > 0) {
        Utilities.sleep(SEND_DELAY_MS);
      }
      attempts++;

      try {
        const result = processAndSendClassroomItem_(cfg, item);
        if (result && result.ok) {
          // قاعدة أمان حرجة: لا يُسجَّل seen_ إلا بعد تأكيد HTTP 200 و ok === true من Telegram
          markFileSeen_(props, allProps, item.driveFileId);
          clearFileFailure_(props, allProps, item.driveFileId);
          sentCount++;
        } else if (result && result.rateLimited) {
          failedCount++;
          Logger.log('⏸️ تم إيقاف الدورة مؤقتاً بسبب Telegram 429 (retry_after=%ss) دون معاقبة الملف %s.', result.retryAfterSec || '?', item.driveFileId);
          break;
        } else {
          failedCount++;
          const backoffSec = recordFileFailure_(props, allProps, item.driveFileId, nowSec);
          Logger.log('⚠️ تعذر إرسال الملف %s (%s) — لم يُسجل كـ seen_ (إعادة المحاولة بعد %ss).', item.fileName, item.driveFileId, backoffSec);
        }
      } catch (err) {
        failedCount++;
        const backoffSec = recordFileFailure_(props, allProps, item.driveFileId, nowSec);
        Logger.log('❌ خطأ أثناء معالجة الملف %s (%s): %s (إعادة المحاولة بعد %ss).', item.fileName, item.driveFileId, sanitizeError_(err, cfg.botToken), backoffSec);
      }
    }

    pruneOldPropertiesIfNeeded_(props, allProps);

    Logger.log(
      '🏁 انتهت الدورة: تم إرسال %s | محاولات %s | فشل %s | مؤجّل (backoff) %s | المتبقي للدورات القادمة %s',
      sentCount,
      attempts,
      failedCount,
      skippedBackoff,
      Math.max(0, unseen.length - sentCount)
    );
  } finally {
    lock.releaseLock();
  }
}

/**
 * تُشغَّل مرة واحدة فقط قبل تفعيل الـ Trigger لتسجيل جميع الملفات القديمة
 * الموجودة حالياً في الصفوف الستة كـ seen_<driveFileId> دون إرسالها للكروب.
 */
function seedExistingFiles() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(LOCK_TIMEOUT_MS)) {
    Logger.log('⏳ يوجد تشغيل آخر قيد التنفيذ حالياً؛ أعد المحاولة بعد قليل.');
    return;
  }

  try {
    const props = PropertiesService.getScriptProperties();
    const allProps = props.getProperties() || {};
    const allItems = collectAllClassroomDriveFiles_();
    const nowEpochStr = getEpochSecondsString_();

    let newlySeeded = 0;
    let alreadySeen = 0;
    const batch = {};
    let batchSize = 0;

    for (let i = 0; i < allItems.length; i++) {
      const fileId = allItems[i].driveFileId;
      if (isFileSeen_(allProps, fileId)) {
        alreadySeen++;
        continue;
      }
      const key = SEEN_KEY_PREFIX + fileId;
      batch[key] = nowEpochStr;
      allProps[key] = nowEpochStr;
      batchSize++;
      newlySeeded++;

      if (batchSize >= 50) {
        props.setProperties(batch, false);
        for (const k in batch) {
          delete batch[k];
        }
        batchSize = 0;
      }
    }

    if (batchSize > 0) {
      props.setProperties(batch, false);
    }

    pruneOldPropertiesIfNeeded_(props, allProps);

    Logger.log(
      '🌱 اكتملت التهيئة المبدئية (seedExistingFiles): إجمالي الملفات %s | تم تسجيل %s كقديم | مسجل مسبقاً %s.',
      allItems.length,
      newlySeeded,
      alreadySeen
    );
  } finally {
    lock.releaseLock();
  }
}

/**
 * دالة اختبار: ترسل أحدث ملف واحد فقط من الصفوف الستة إلى كروب المراجعة
 * للتحقق من الربط الكامل مع البوت دون تسجيله كـ seen_ افتراضياً.
 *
 * @param {boolean} [markAsSeen=false] - مرّر true فقط إذا أردت تسجيله كـ seen_ بعد الاختبار.
 */
function testSendLatestOne(markAsSeen) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(LOCK_TIMEOUT_MS)) {
    Logger.log('⏳ يوجد تشغيل آخر قيد التنفيذ حالياً؛ تم تخطي testSendLatestOne لمنع التكرار.');
    return;
  }

  try {
    const shouldMark = markAsSeen === true;
    const cfg = getRuntimeConfig_();
    const props = PropertiesService.getScriptProperties();
    const allItems = collectAllClassroomDriveFiles_();

    if (allItems.length === 0) {
      Logger.log('⚠️ لم يتم العثور على أي مرفقات Drive في الصفوف الستة.');
      return;
    }

    // الأحدث أولاً
    allItems.sort(function (a, b) {
      return b.timestampMs - a.timestampMs;
    });

    const latest = allItems[0];
    Logger.log(
      '🧪 اختبار إرسال أحدث ملف: [%s] %s (driveFileId=%s, source=%s)',
      latest.subjectName,
      latest.fileName,
      latest.driveFileId,
      latest.sourceType
    );

    const result = processAndSendClassroomItem_(cfg, latest);
    if (result && result.ok) {
      if (shouldMark) {
        const allProps = props.getProperties() || {};
        markFileSeen_(props, allProps, latest.driveFileId);
        clearFileFailure_(props, allProps, latest.driveFileId);
        pruneOldPropertiesIfNeeded_(props, allProps);
        Logger.log('✅ نجح الإرسال الاختباري وتم تسجيل seen_%s.', latest.driveFileId);
      } else {
        Logger.log('✅ نجح الإرسال الاختباري (لم يُسجّل كـ seen_ لسهولة إعادة الاختبار).');
      }
    } else {
      Logger.log('❌ فشل الإرسال الاختباري للملف %s.', latest.fileName);
    }
  } finally {
    lock.releaseLock();
  }
}

// ----------------------------------------------------------------------------
// 4. جمع المرفقات من مصادر Google Classroom الثلاثة
// ----------------------------------------------------------------------------

/**
 * يجمع جميع مرفقات driveFile من المصادر الثلاثة لكل الصفوف في COURSE_SUBJECT_MAP.
 * كل صف وكل مصدر محمي بـ try/catch مستقل.
 *
 * @returns {Array<Object>}
 */
function collectAllClassroomDriveFiles_() {
  const results = [];
  const dedupInRun = {};
  const courseIds = Object.keys(COURSE_SUBJECT_MAP);

  for (let i = 0; i < courseIds.length; i++) {
    const courseId = courseIds[i];
    const subjectMeta = COURSE_SUBJECT_MAP[courseId];

    // 1) CourseWorkMaterials
    try {
      const materialsPosts = listPaginated_(function (pageToken) {
        return Classroom.Courses.CourseWorkMaterials.list(courseId, {
          pageSize: 50,
          pageToken: pageToken || undefined,
        });
      }, 'courseWorkMaterial');

      extractDriveMaterialsFromPosts_(materialsPosts, courseId, subjectMeta, 'مادة دراسية', results, dedupInRun);
    } catch (err) {
      Logger.log('⚠️ خطأ في CourseWorkMaterials للصف %s (%s): %s', courseId, subjectMeta.name, err);
    }

    // 2) CourseWork
    try {
      const workPosts = listPaginated_(function (pageToken) {
        return Classroom.Courses.CourseWork.list(courseId, {
          pageSize: 50,
          pageToken: pageToken || undefined,
        });
      }, 'courseWork');

      extractDriveMaterialsFromPosts_(workPosts, courseId, subjectMeta, 'واجب / نشاط', results, dedupInRun);
    } catch (err) {
      Logger.log('⚠️ خطأ في CourseWork للصف %s (%s): %s', courseId, subjectMeta.name, err);
    }

    // 3) Announcements (ساحة المشاركات)
    try {
      const announcements = listPaginated_(function (pageToken) {
        return Classroom.Courses.Announcements.list(courseId, {
          pageSize: 50,
          pageToken: pageToken || undefined,
        });
      }, 'announcements');

      extractDriveMaterialsFromPosts_(announcements, courseId, subjectMeta, 'ساحة المشاركات', results, dedupInRun);
    } catch (err) {
      Logger.log('⚠️ خطأ في Announcements للصف %s (%s): %s', courseId, subjectMeta.name, err);
    }
  }

  return results;
}

/**
 * مساعد لجلب كافة الصفحات من نقاط نهاية Classroom API.
 */
function listPaginated_(fetcherFn, listKey) {
  const collected = [];
  let pageToken = null;
  let guard = 0;

  do {
    const resp = fetcherFn(pageToken);
    if (resp && Array.isArray(resp[listKey])) {
      for (let i = 0; i < resp[listKey].length; i++) {
        collected.push(resp[listKey][i]);
      }
    }
    pageToken = resp && resp.nextPageToken ? resp.nextPageToken : null;
    guard++;
  } while (pageToken && guard < 20);

  if (pageToken) {
    Logger.log(
      '⚠️ تحذير: توقفت عملية جلب الصفحات لـ %s عند الحد الأقصى (%s صفحة) مع بقاء nextPageToken — قد توجد عناصر لم تُجلب.',
      listKey,
      guard
    );
  }

  return collected;
}

/**
 * يستخرج مرفقات driveFile من مصفوفة منشورات Classroom.
 */
function extractDriveMaterialsFromPosts_(posts, courseId, subjectMeta, sourceType, outResults, dedupInRun) {
  for (let i = 0; i < posts.length; i++) {
    const post = posts[i];
    if (!post || !Array.isArray(post.materials) || post.materials.length === 0) {
      continue;
    }

    const postTitle = String(post.title || post.text || '').replace(/\s+/g, ' ').trim();
    const rawTime = post.updateTime || post.creationTime || '';
    const timestampMs = rawTime ? Date.parse(rawTime) || 0 : 0;

    for (let j = 0; j < post.materials.length; j++) {
      const mat = post.materials[j];
      if (!mat || !mat.driveFile) {
        continue;
      }

      // في Classroom API يكون الكائن متداخلاً: mat.driveFile.driveFile
      const df = mat.driveFile.driveFile ? mat.driveFile.driveFile : mat.driveFile;
      const driveFileId = df && df.id ? String(df.id).trim() : '';
      if (!driveFileId) {
        continue;
      }

      const dedupKey = courseId + ':' + driveFileId;
      if (dedupInRun[dedupKey]) {
        continue;
      }
      dedupInRun[dedupKey] = true;

      const fileName = String(df.title || 'Untitled').trim();
      const driveUrl = String(
        df.alternateLink || ('https://drive.google.com/file/d/' + driveFileId + '/view')
      ).trim();

      outResults.push({
        courseId: courseId,
        subjectId: subjectMeta.subjectId,
        subjectName: subjectMeta.name,
        sourceType: sourceType,
        postTitle: postTitle,
        driveFileId: driveFileId,
        fileName: fileName,
        driveUrl: driveUrl,
        timestampMs: timestampMs,
      });
    }
  }
}

// ----------------------------------------------------------------------------
// 5. معالجة الملف: فلتر الدرجات + تحويل Workspace + فحص الحجم + الإرسال لتليجرام
// ----------------------------------------------------------------------------

/**
 * يعالج مرفق Classroom ويرسله إلى Telegram.
 * يعيد true فقط إذا أعاد Telegram HTTP 200 و ok === true.
 *
 * @param {{ botToken: string, reviewChatId: string }} cfg
 * @param {Object} item
 * @returns {boolean}
 */
function processAndSendClassroomItem_(cfg, item) {
  let driveFile;
  let mimeType;
  let realFileName;
  try {
    driveFile = DriveApp.getFileById(item.driveFileId);
    // فحص نوع الملف (mimeType) أولاً قبل getSize() لأن Docs/Slides تعيد حجماً 0
    mimeType = String(driveFile.getMimeType() || '').trim();
    realFileName = String(driveFile.getName() || item.fileName || 'file').trim();
    item.fileName = realFileName;
  } catch (err) {
    Logger.log('⚠️ تعذر فتح الملف من Drive (%s): %s', item.driveFileId, sanitizeError_(err, cfg.botToken));
    return sendLinkOnlyNotice_(
      cfg,
      item,
      '⚠️ <b>تعذر قراءة الملف تلقائياً من Google Drive</b> (ربما يحتاج صلاحية وصول).'
    );
  }

  // حل اختصار Drive إن وُجد (بحد أقصى MAX_SHORTCUT_DEPTH قفزات ومع منع الحلقات)
  if (mimeType === GOOGLE_MIME_SHORTCUT) {
    const visitedIds = {};
    visitedIds[String(item.driveFileId)] = true;
    let depth = 0;

    try {
      while (mimeType === GOOGLE_MIME_SHORTCUT && depth < MAX_SHORTCUT_DEPTH) {
        if (typeof driveFile.getTargetId !== 'function') {
          throw new Error('Drive shortcut does not expose getTargetId()');
        }
        const targetId = String(driveFile.getTargetId() || '').trim();
        if (!targetId) {
          throw new Error('Shortcut has empty targetId');
        }
        if (visitedIds[targetId]) {
          throw new Error('Shortcut cycle detected at ' + targetId);
        }
        visitedIds[targetId] = true;
        driveFile = DriveApp.getFileById(targetId);
        mimeType = String(driveFile.getMimeType() || '').trim();
        realFileName = String(driveFile.getName() || realFileName || 'file').trim();
        item.fileName = realFileName;
        depth++;
      }

      if (mimeType === GOOGLE_MIME_SHORTCUT) {
        throw new Error('Shortcut exceeded max resolution depth (' + MAX_SHORTCUT_DEPTH + ')');
      }
    } catch (err) {
      Logger.log('⚠️ تعذر حل اختصار Drive (%s): %s', item.driveFileId, sanitizeError_(err, cfg.botToken));
      return sendLinkOnlyNotice_(
        cfg,
        item,
        '⚠️ <b>تعذر فتح اختصار Google Drive تلقائياً</b> (الهدف غير متاح أو يحتاج صلاحية وصول).'
      );
    }
  }

  // 1) فلتر أمان الدرجات والحضور (يشمل Google Sheets والامتدادات والكلمات الحساسة)
  if (isGradeOrAttendanceRisk_(mimeType, realFileName, item.postTitle)) {
    const alertText = buildGradeAlertMessage_(item);
    return sendTelegramMessage_(cfg, alertText);
  }

  // 2) تحويل Google Slides / Docs إلى PDF، أو فحص حجم الملف العادي قبل تحميل Blob
  let uploadBlob = null;

  if (mimeType === GOOGLE_MIME_SLIDES || mimeType === GOOGLE_MIME_DOCS) {
    try {
      const pdfBlob = driveFile.getAs('application/pdf');
      const pdfName = ensurePdfExtension_(realFileName);
      pdfBlob.setName(pdfName);

      const convertedBytes = pdfBlob.getBytes().length;
      if (convertedBytes >= MAX_FILE_BYTES) {
        const sizeMb = (convertedBytes / (1024 * 1024)).toFixed(1);
        return sendOversizedNotice_(cfg, item, sizeMb);
      }
      uploadBlob = pdfBlob;
    } catch (err) {
      const safeErr = sanitizeError_(err, cfg.botToken);
      Logger.log('⚠️ تعذر تحويل ملف Google Workspace (%s) إلى PDF: %s', item.driveFileId, safeErr);
      if (/size|large|exceed|limit|memory|too\s+big/i.test(safeErr)) {
        return sendOversizedNotice_(cfg, item, '>45');
      }
      return sendLinkOnlyNotice_(
        cfg,
        item,
        '⚠️ <b>تعذر تحويل ملف Google Workspace إلى PDF تلقائياً</b> — راجعه عبر رابط Drive.'
      );
    }
  } else if (mimeType.indexOf('application/vnd.google-apps.') === 0) {
    // أنواع Google Workspace أخرى غير قابلة للرفع المباشر كملف (مثل Forms)
    return sendLinkOnlyNotice_(
      cfg,
      item,
      'ℹ️ <b>ملف Google Workspace غير قابل للرفع المباشر</b> — راجعه عبر رابط Drive.'
    );
  } else {
    // ملف عادي: افحص الحجم قبل getBlob() لتجنب نفاد ذاكرة Apps Script
    const fileSize = Number(driveFile.getSize() || 0);
    if (fileSize >= MAX_FILE_BYTES) {
      const sizeMb = (fileSize / (1024 * 1024)).toFixed(1);
      return sendOversizedNotice_(cfg, item, sizeMb);
    }
    uploadBlob = driveFile.getBlob();
    if (!uploadBlob.getName()) {
      uploadBlob.setName(realFileName);
    }
  }

  // 3) التخمين الذكي للنوع (k) والرقم (num) وتوليد الهاش المختصر (h12)
  const kindCode = inferKindCode_(realFileName, item.postTitle);
  const lectureNum = inferLectureNumber_(realFileName, item.postTitle, item.subjectName);
  const h12 = computeShortHash12_(item.courseId, item.driveFileId);

  const replyMarkup = buildReviewKeyboard_(item.subjectId, kindCode, lectureNum, h12);
  const caption = buildReviewCaption_(item, kindCode, lectureNum);

  const sendResult = sendTelegramDocument_(cfg, uploadBlob, caption, replyMarkup);
  if (!sendResult.ok && !sendResult.rateLimited && /caption\s*(?:is\s*)?too\s+long/i.test(sendResult.errorDescription || '')) {
    Logger.log('⚠️ Telegram رفض طول الكابشن للملف %s — سيتم الإرسال كإشعار رابط نصي آمن.', item.driveFileId);
    return sendLinkOnlyNotice_(
      cfg,
      item,
      '📥 <b>ملف جديد من Google Classroom</b> (تعذر إرفاق الكابشن لتجاوز الحد المسموح).'
    );
  }
  return sendResult;
}

// ----------------------------------------------------------------------------
// 6. فلتر الدرجات والحضور
// ----------------------------------------------------------------------------

/**
 * يتحقق مما إذا كان الملف يخص درجات/سعي/حضور/كويز أو جدول بيانات.
 *
 * @param {string} mimeType
 * @param {string} fileName
 * @param {string} postTitle
 * @returns {boolean}
 */
function isGradeOrAttendanceRisk_(mimeType, fileName, postTitle) {
  const mimeLower = String(mimeType || '').toLowerCase();
  if (SPREADSHEET_MIMES.indexOf(mimeLower) !== -1) {
    return true;
  }

  const nameStr = String(fileName || '').trim();
  if (SPREADSHEET_EXT_RE.test(nameStr)) {
    return true;
  }

  const combinedRaw = (nameStr + ' ' + String(postTitle || '')).trim();
  if (ENGLISH_GRADE_KEYWORDS_RE.test(combinedRaw)) {
    return true;
  }

  const normalizedAr = normalizeArabicForMatch_(combinedRaw);
  for (let i = 0; i < ARABIC_GRADE_KEYWORDS.length; i++) {
    if (normalizedAr.indexOf(normalizeArabicForMatch_(ARABIC_GRADE_KEYWORDS[i])) !== -1) {
      return true;
    }
  }

  return false;
}

// ----------------------------------------------------------------------------
// 7. التخمين الذكي للنوع (k) ورقم المحاضرة (num) والهاش (h12) وعقد الأزرار
// ----------------------------------------------------------------------------

/**
 * يحوّل الأرقام العربية الهندية (٠-٩) والفارسية (۰-۹) إلى (0-9).
 * @param {string} text
 * @returns {string}
 */
function normalizeDigits_(text) {
  return String(text || '')
    .replace(/[\u0660-\u0669]/g, function (ch) {
      return String(ch.charCodeAt(0) - 0x0660);
    })
    .replace(/[\u06F0-\u06F9]/g, function (ch) {
      return String(ch.charCodeAt(0) - 0x06F0);
    });
}

/**
 * توحيد الحروف العربية للمطابقة غير الحساسة للتشكيل والهمزات.
 * @param {string} text
 * @returns {string}
 */
function normalizeArabicForMatch_(text) {
  return normalizeDigits_(text)
    .replace(/[\u064B-\u065F\u0670\u0640]/g, '')
    .replace(/[أإآٱ]/g, 'ا')
    .replace(/ى/g, 'ي')
    .replace(/ة/g, 'ه')
    .toLowerCase();
}

/**
 * تخمين رمز النوع k المطابق لعقد bot/handlers/classroom_review.py:
 *   - 'ls' : ملخص عملي
 *   - 's'  : ملخص نظري
 *   - 'b'  : عملي / مختبر
 *   - 'g'  : مصدر / كتاب / مرجع
 *   - 'l'  : محاضرة نظري (افتراضي)
 *
 * @param {string} fileName
 * @param {string} postTitle
 * @returns {string}
 */
function inferKindCode_(fileName, postTitle) {
  const combinedEn = normalizeDigits_(String(fileName || '') + ' ' + String(postTitle || '')).toLowerCase();
  const combinedAr = normalizeArabicForMatch_(String(fileName || '') + ' ' + String(postTitle || ''));

  const isSummary =
    /(^|[^a-z])(summary|summaries|review|revision|cheat[\s_-]*sheet|condensed)($|[^a-z])/i.test(combinedEn) ||
    /(ملخص|تلخيص|مراجعه|خلاصه)/.test(combinedAr);

  const isLab =
    /(^|[^a-z])(lab\d*|laboratory|practical|exp\d*|experiment|worksheet|hands[\s_-]*on)($|[^a-z])/i.test(combinedEn) ||
    /(عملي|مختبر|تجربه|تطبيق عملي)/.test(combinedAr);

  const isGuide =
    /(^|[^a-z])(reference|textbook|book|syllabus|handbook|manual|guide|outline|course[\s_-]*plan)($|[^a-z])/i.test(combinedEn) ||
    /(مصدر|مصادر|مرجع|مراجع|كتاب|منهج|مفردات|خطه الماده)/.test(combinedAr);

  if (isSummary && isLab) {
    return 'ls';
  }
  if (isSummary) {
    return 's';
  }
  if (isLab) {
    return 'b';
  }
  if (isGuide) {
    return 'g';
  }
  return 'l';
}

/**
 * تخمين رقم المحاضرة (1..99) من اسم الملف أولاً ثم عنوان المنشور،
 * مع استثناء السنوات (2020-2039) والتواريخ وأرقام أسماء المواد (مثل Mathematics 2 / Computer II).
 *
 * @param {string} fileName
 * @param {string} postTitle
 * @param {string} subjectName
 * @returns {number}
 */
function inferLectureNumber_(fileName, postTitle, subjectName) {
  const fromFile = extractNumberFromText_(stripFileExtension_(fileName), subjectName, true);
  if (fromFile !== null) {
    return fromFile;
  }

  const fromTitle = extractNumberFromText_(postTitle, subjectName, false);
  if (fromTitle !== null) {
    return fromTitle;
  }

  return 1;
}

/**
 * استخراج رقم المحاضرة من نص معيّن بعد تنظيف الضوضاء.
 * @param {string} rawText
 * @param {string} subjectName
 * @param {boolean} allowLooseFallback
 * @returns {number|null}
 */
function extractNumberFromText_(rawText, subjectName, allowLooseFallback) {
  if (!rawText) {
    return null;
  }

  let text = normalizeDigits_(String(rawText));

  // إزالة اسم المادة ومرادفاتها العددية الشائعة (مثل Mathematics 2 / Math 2 / Computer 2)
  if (subjectName) {
    const escapedSubj = String(subjectName).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    text = text.replace(new RegExp(escapedSubj, 'gi'), ' ');
  }
  text = text.replace(
    /\b(?:math(?:ematic|ematics)?|computer|english|arabic|logic|stage|year|semester|course|term)\s*(?:ii|iii|iv|\|\||[1-4])\b/gi,
    ' '
  );
  text = text.replace(/(?:المرحلة|المرحله|الكورس|الفصل الدراسي|السنة|السنه)\s*(?:الاولى|الأولى|الثانية|الثانيه|الثالثة|الثالثه|الرابعة|الرابعه|[1-4])/g, ' ');

  // إزالة التواريخ الكاملة والسنوات (2020 - 2039) وأرقام الإصدارات مثل v2
  text = text
    .replace(/\b20[2-3]\d(?:[-/.]\d{1,2}(?:[-/.]\d{1,2})?)?\b/g, ' ')
    .replace(/\b\d{1,2}[-/.]\d{1,2}[-/.](?:20)?[2-3]\d\b/g, ' ')
    .replace(/\bv\d+(?:\.\d+)*\b/gi, ' ');

  // 1) نمط صريح: كلمة مفتاحية (إنجليزية أو عربية) متبوعة برقم (يدعم الفاصل _ مثل Lab_02_Intro)
  const explicitEn =
    /(?:lec(?:ture)?s?|lab|ch(?:apter)?|unit|week|exp(?:eriment)?|sheet|tutorial|lesson|session|slide|topic|part|no\.?)\s*(?:#|:|-|_|\.|رقم)?\s*0*([1-9]\d?)(?![0-9])/i;
  const mEn = text.match(explicitEn);
  if (mEn) {
    return clampLectureNum_(parseInt(mEn[1], 10));
  }

  const normalizedAr = normalizeArabicForMatch_(text);
  const explicitAr =
    /(?:محاضره|المحاضره|مختبر|المختبر|عملي|العملي|فصل|الفصل|تجربه|التجربه|درس|الدرس|ملخص|اسبوع|الاسبوع|جزء|الجزء)\s*(?:رقم|#|:|-|_|\.)?\s*0*([1-9]\d?)(?![0-9])/;
  const mAr = normalizedAr.match(explicitAr);
  if (mAr) {
    return clampLectureNum_(parseInt(mAr[1], 10));
  }

  // 2) اختصار مضغوط مثل L1 / L04 / L04_Intro / W2 / CH3
  const compactMatch = text.match(/(?:^|[\s_\-\[(])(?:l|w|ch|exp)\s*0*([1-9]\d?)(?=$|[\s_\-\])])/i);
  if (compactMatch) {
    return clampLectureNum_(parseInt(compactMatch[1], 10));
  }

  // 3) الأعداد الترتيبية العربية
  const arOrdinals = [
    ['العاشرة', 10], ['العاشره', 10], ['التاسعة', 9], ['التاسعه', 9],
    ['الثامنة', 8], ['الثامنه', 8], ['السابعة', 7], ['السابعه', 7],
    ['السادسة', 6], ['السادسه', 6], ['الخامسة', 5], ['الخامسه', 5],
    ['الرابعة', 4], ['الرابعه', 4], ['الثالثة', 3], ['الثالثه', 3],
    ['الثانية', 2], ['الثانيه', 2], ['الاولى', 1], ['الأولى', 1],
  ];
  for (let i = 0; i < arOrdinals.length; i++) {
    if (normalizedAr.indexOf(normalizeArabicForMatch_(arOrdinals[i][0])) !== -1) {
      return arOrdinals[i][1];
    }
  }

  // 4) كحل احتياطي لاسم الملف فقط: أول رقم مستقل ضمن 1..99
  if (allowLooseFallback) {
    const looseMatch = text.match(/(?:^|[\s_\-\[(#])0*([1-9]\d?)(?:$|[\s_\-\])])/);
    if (looseMatch) {
      return clampLectureNum_(parseInt(looseMatch[1], 10));
    }
  }

  return null;
}

function clampLectureNum_(num) {
  if (isNaN(num) || num < 1) {
    return 1;
  }
  if (num > 99) {
    return 99;
  }
  return num;
}

/**
 * توليد الهاش المختصر h12: أول 12 خانة hex صغيرة من SHA-256(courseId + ":" + driveFileId).
 *
 * @param {string} courseId
 * @param {string} driveFileId
 * @returns {string}
 */
function computeShortHash12_(courseId, driveFileId) {
  const raw = String(courseId) + ':' + String(driveFileId);
  const digest = Utilities.computeDigest(
    Utilities.DigestAlgorithm.SHA_256,
    raw,
    Utilities.Charset.UTF_8
  );

  let hex = '';
  for (let i = 0; i < digest.length; i++) {
    const b = (digest[i] + 256) % 256;
    hex += (b < 16 ? '0' : '') + b.toString(16);
  }
  return hex.slice(0, 12);
}

/**
 * بناء لوحة الأزرار المطابقة حرفياً لعقد الخطوة 4 في bot/handlers/classroom_review.py
 * مع التحقق أن طول كل callback_data أقل من 64 بايت.
 */
function buildReviewKeyboard_(subjectId, kindCode, lectureNum, h12) {
  const cbOk = 'cr:ok:' + subjectId + ':' + kindCode + ':' + lectureNum + ':' + h12;
  const cbEd = 'cr:ed:' + subjectId + ':' + kindCode + ':' + lectureNum + ':' + h12;
  const cbNo = 'cr:no:' + h12;

  assertCallbackSize_(cbOk);
  assertCallbackSize_(cbEd);
  assertCallbackSize_(cbNo);

  return {
    inline_keyboard: [
      [
        { text: '✅ اعتماد ونشر', callback_data: cbOk },
        { text: '✏️ تعديل', callback_data: cbEd },
      ],
      [
        { text: '🗑️ تجاهل', callback_data: cbNo },
      ],
    ],
  };
}

function assertCallbackSize_(callbackData) {
  const bytes = Utilities.newBlob(callbackData).getBytes().length;
  if (bytes >= MAX_CALLBACK_BYTES) {
    throw new Error('تجاوز callback_data الحد المسموح (64 بايت): ' + callbackData + ' (' + bytes + 'B)');
  }
}

// ----------------------------------------------------------------------------
// 8. تنسيق الكابشن والرسائل (HTML آمن < 950 حرفاً)
// ----------------------------------------------------------------------------

function escapeHtml_(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function truncateText_(text, maxLen) {
  const str = String(text || '');
  if (maxLen <= 0) {
    return '';
  }
  if (str.length <= maxLen) {
    return str;
  }
  let cut = Math.max(1, maxLen - 1);
  // تجنب قطع زوج بدائل UTF-16 (surrogate pair)
  const prevCode = str.charCodeAt(cut - 1);
  if (prevCode >= 0xD800 && prevCode <= 0xDBFF) {
    cut = Math.max(0, cut - 1);
  }
  return str.slice(0, cut) + '…';
}

function buildReviewCaption_(item, kindCode, lectureNum) {
  const kindLabel = KIND_LABELS[kindCode] || KIND_LABELS.l;
  const rawTitle = item.postTitle ? String(item.postTitle) : 'بدون عنوان';
  const rawFile = String(item.fileName || 'file');
  const rawSubject = String(item.subjectName || '');
  const rawSource = String(item.sourceType || '');
  const rawUrl = String(item.driveUrl || '');

  function render_(subjectLimit, sourceLimit, titleLimit, fileLimit, includeLink) {
    const lines = [
      '📥 <b>ملف جديد من Google Classroom</b>',
      '• المادة: <b>' + escapeHtml_(truncateText_(rawSubject, subjectLimit)) + '</b>',
      '• التخمين: <b>' + escapeHtml_(kindLabel) + ' #' + lectureNum + '</b>',
      '• المصدر: ' + escapeHtml_(truncateText_(rawSource, sourceLimit)),
    ];
    if (titleLimit > 0) {
      lines.push('• العنوان: ' + escapeHtml_(truncateText_(rawTitle, titleLimit)));
    }
    if (fileLimit > 0) {
      lines.push('• الملف: <code>' + escapeHtml_(truncateText_(rawFile, fileLimit)) + '</code>');
    }
    if (includeLink && rawUrl) {
      lines.push('🔗 <a href="' + escapeHtml_(rawUrl) + '">فتح في Google Drive</a>');
    }
    return lines.join('\n');
  }

  // تقليص النص الخام قبل escapeHtml_ للحفاظ على سلامة كيانات ووسوم HTML
  const presets = [
    [120, 80, 220, 160, true],
    [120, 80, 80, 160, true],
    [100, 60, 80, 60, true],
    [60, 40, 40, 40, true],
    [40, 25, 0, 25, true],
    [40, 25, 0, 25, false],
    [20, 15, 0, 0, false],
  ];

  let caption = '';
  for (let i = 0; i < presets.length; i++) {
    const p = presets[i];
    caption = render_(p[0], p[1], p[2], p[3], p[4]);
    if (caption.length <= MAX_CAPTION_LEN) {
      return caption;
    }
    if (i >= 3 && caption.length <= TELEGRAM_MAX_CAPTION_LEN) {
      return caption;
    }
  }

  return caption.length <= TELEGRAM_MAX_CAPTION_LEN
    ? caption
    : '📥 <b>ملف جديد من Google Classroom</b>';
}

function buildGradeAlertMessage_(item) {
  const titlePreview = item.postTitle ? truncateText_(item.postTitle, 240) : 'بدون عنوان';
  return [
    '⚠️ <b>ملف درجات/حضور محتمل — لم يُفعّل النشر السريع</b>',
    '• المادة: <b>' + escapeHtml_(item.subjectName) + '</b>',
    '• المصدر: ' + escapeHtml_(item.sourceType),
    '• العنوان: ' + escapeHtml_(titlePreview),
    '• الملف: <code>' + escapeHtml_(truncateText_(item.fileName, 160)) + '</code>',
    '🔗 <a href="' + escapeHtml_(item.driveUrl) + '">مراجعة الملف في Google Drive</a>',
  ].join('\n');
}

function sendOversizedNotice_(cfg, item, sizeMb) {
  const titlePreview = item.postTitle ? truncateText_(item.postTitle, 240) : 'بدون عنوان';
  const msg = [
    '📦 <b>ملف كبير يتجاوز الحد الآمن (45 MB) — لم يُفعّل النشر السريع</b>',
    '• المادة: <b>' + escapeHtml_(item.subjectName) + '</b>',
    '• الحجم: <b>' + escapeHtml_(sizeMb) + ' MB</b>',
    '• العنوان: ' + escapeHtml_(titlePreview),
    '• الملف: <code>' + escapeHtml_(truncateText_(item.fileName, 160)) + '</code>',
    '🔗 <a href="' + escapeHtml_(item.driveUrl) + '">تحميل الملف من Google Drive</a>',
  ].join('\n');

  return sendTelegramMessage_(cfg, msg);
}

function sendLinkOnlyNotice_(cfg, item, headerHtml) {
  const titlePreview = item.postTitle ? truncateText_(item.postTitle, 240) : 'بدون عنوان';
  const msg = [
    headerHtml,
    '• المادة: <b>' + escapeHtml_(item.subjectName) + '</b>',
    '• العنوان: ' + escapeHtml_(titlePreview),
    '• الملف: <code>' + escapeHtml_(truncateText_(item.fileName, 160)) + '</code>',
    '🔗 <a href="' + escapeHtml_(item.driveUrl) + '">فتح في Google Drive</a>',
  ].join('\n');

  return sendTelegramMessage_(cfg, msg);
}

// ----------------------------------------------------------------------------
// 9. استدعاءات Telegram Bot API (مع التحقق الصارم من HTTP 200 و ok === true)
// ----------------------------------------------------------------------------

function sendTelegramDocument_(cfg, fileBlob, captionHtml, replyMarkup) {
  const url = 'https://api.telegram.org/bot' + cfg.botToken + '/sendDocument';
  const payload = {
    chat_id: String(cfg.reviewChatId),
    document: fileBlob,
    caption: captionHtml,
    parse_mode: 'HTML',
    reply_markup: JSON.stringify(replyMarkup),
  };

  return fetchTelegramWithRetry_(cfg, url, {
    method: 'post',
    payload: payload,
    muteHttpExceptions: true,
  }, 'sendDocument');
}

function sendTelegramMessage_(cfg, textHtml) {
  const url = 'https://api.telegram.org/bot' + cfg.botToken + '/sendMessage';
  const payload = {
    chat_id: String(cfg.reviewChatId),
    text: textHtml,
    parse_mode: 'HTML',
    disable_web_page_preview: true,
  };

  return fetchTelegramWithRetry_(cfg, url, {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  }, 'sendMessage');
}

function fetchTelegramWithRetry_(cfg, url, options, methodName) {
  let lastResult = { ok: false, statusCode: 0, rateLimited: false, retryAfterSec: 0, errorDescription: 'unknown error' };

  for (let attempt = 0; attempt <= MAX_429_RETRIES_PER_REQUEST; attempt++) {
    let response;
    try {
      response = UrlFetchApp.fetch(url, options);
    } catch (err) {
      const safeErr = sanitizeError_(err, cfg.botToken);
      Logger.log('❌ خطأ شبكة أثناء استدعاء Telegram %s: %s', methodName, safeErr);
      return { ok: false, statusCode: 0, rateLimited: false, retryAfterSec: 0, errorDescription: safeErr };
    }

    lastResult = isTelegramSuccessResponse_(response, methodName, cfg.botToken);
    if (lastResult.ok || !lastResult.rateLimited) {
      return lastResult;
    }

    const retryAfterSec = Number(lastResult.retryAfterSec || 0);
    if (attempt < MAX_429_RETRIES_PER_REQUEST && retryAfterSec > 0 && retryAfterSec <= MAX_RETRY_AFTER_SEC) {
      Logger.log('⏳ Telegram %s أعاد 429 — انتظار %ss ثم إعادة المحاولة (%s/%s).', methodName, retryAfterSec, attempt + 1, MAX_429_RETRIES_PER_REQUEST);
      Utilities.sleep(Math.ceil(retryAfterSec * 1000));
      continue;
    }

    return lastResult;
  }

  return lastResult;
}

function isTelegramSuccessResponse_(response, methodName, botToken) {
  const statusCode = response.getResponseCode();
  const bodyText = response.getContentText();
  const safeBody = sanitizeError_(bodyText, botToken);

  let parsed = null;
  try {
    parsed = JSON.parse(bodyText);
  } catch (err) {
    if (statusCode === 200) {
      Logger.log('❌ تعذر تحليل استجابة Telegram %s: %s', methodName, sanitizeError_(err, botToken));
      return { ok: false, statusCode: statusCode, rateLimited: false, retryAfterSec: 0, errorDescription: 'invalid json' };
    }
  }

  if (statusCode === 429) {
    const retryAfterRaw = parsed && parsed.parameters ? Number(parsed.parameters.retry_after || 0) : 0;
    const retryAfterSec = !isNaN(retryAfterRaw) && retryAfterRaw > 0 ? retryAfterRaw : 5;
    Logger.log('⚠️ Telegram %s أعاد HTTP 429 (retry_after=%ss): %s', methodName, retryAfterSec, safeBody);
    return {
      ok: false,
      statusCode: 429,
      rateLimited: true,
      retryAfterSec: retryAfterSec,
      errorDescription: sanitizeError_((parsed && parsed.description) || safeBody, botToken),
    };
  }

  if (statusCode !== 200) {
    Logger.log('❌ Telegram %s أعاد HTTP %s: %s', methodName, statusCode, safeBody);
    return {
      ok: false,
      statusCode: statusCode,
      rateLimited: false,
      retryAfterSec: 0,
      errorDescription: sanitizeError_((parsed && parsed.description) || safeBody, botToken),
    };
  }

  if (parsed && parsed.ok === true) {
    return { ok: true, statusCode: 200, rateLimited: false, retryAfterSec: 0, errorDescription: '' };
  }

  Logger.log('❌ Telegram %s أعاد ok !== true: %s', methodName, safeBody);
  return {
    ok: false,
    statusCode: statusCode,
    rateLimited: false,
    retryAfterSec: 0,
    errorDescription: sanitizeError_((parsed && parsed.description) || safeBody, botToken),
  };
}

function sanitizeError_(errOrText, botToken) {
  let msg = String(errOrText && errOrText.message ? errOrText.message : (errOrText || ''));
  if (botToken) {
    const tokenStr = String(botToken);
    msg = msg.split(tokenStr).join('[REDACTED_TOKEN]');
    try {
      const encoded = encodeURIComponent(tokenStr);
      if (encoded !== tokenStr) {
        msg = msg.split(encoded).join('[REDACTED_TOKEN]');
      }
    } catch (e) {
      // ignore encodeURIComponent edge cases
    }
  }
  return msg.replace(/\b\d{6,15}:[A-Za-z0-9_-]{20,}\b/g, '[REDACTED_TOKEN]');
}

// ----------------------------------------------------------------------------
// 10. أدوات مساعدة للمفاتيح والامتدادات وإدارة حصة PropertiesService
// ----------------------------------------------------------------------------

function getEpochSecondsString_() {
  return String(Math.floor(Date.now() / 1000));
}

function parseSeenTimestampSec_(rawValue) {
  const val = String(rawValue || '').trim();
  if (/^\d+$/.test(val)) {
    const num = parseInt(val, 10);
    return isNaN(num) ? 0 : num;
  }
  const ms = Date.parse(val);
  return isNaN(ms) ? 0 : Math.floor(ms / 1000);
}

function utf8ByteLength_(text) {
  const str = String(text || '');
  let bytes = 0;
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i);
    if (code < 0x80) {
      bytes += 1;
    } else if (code < 0x800) {
      bytes += 2;
    } else if (code >= 0xD800 && code <= 0xDBFF) {
      bytes += 4;
      i++;
    } else {
      bytes += 3;
    }
  }
  return bytes;
}

function isFileSeen_(seenMap, driveFileId) {
  return Object.prototype.hasOwnProperty.call(seenMap, SEEN_KEY_PREFIX + driveFileId);
}

function markFileSeen_(props, seenMap, driveFileId) {
  const key = SEEN_KEY_PREFIX + driveFileId;
  const val = getEpochSecondsString_();
  props.setProperty(key, val);
  seenMap[key] = val;
}

function getFailState_(allProps, driveFileId) {
  const raw = allProps[FAIL_KEY_PREFIX + driveFileId];
  if (!raw) {
    return { count: 0, nextRetrySec: 0 };
  }
  const parts = String(raw).split(':');
  const count = parseInt(parts[0], 10);
  const nextRetrySec = parseInt(parts[1], 10);
  return {
    count: isNaN(count) || count < 0 ? 0 : count,
    nextRetrySec: isNaN(nextRetrySec) || nextRetrySec < 0 ? 0 : nextRetrySec,
  };
}

function isInFailureBackoff_(allProps, driveFileId, nowSec) {
  const state = getFailState_(allProps, driveFileId);
  return state.nextRetrySec > nowSec;
}

function recordFileFailure_(props, allProps, driveFileId, nowSec) {
  const key = FAIL_KEY_PREFIX + driveFileId;
  const prev = getFailState_(allProps, driveFileId);
  const nextCount = prev.count + 1;
  const delaySec = Math.min(FAIL_MAX_BACKOFF_SEC, FAIL_BASE_BACKOFF_SEC * Math.pow(2, Math.min(nextCount - 1, 8)));
  const val = nextCount + ':' + (nowSec + delaySec);
  props.setProperty(key, val);
  allProps[key] = val;
  return delaySec;
}

function clearFileFailure_(props, allProps, driveFileId) {
  const key = FAIL_KEY_PREFIX + driveFileId;
  if (Object.prototype.hasOwnProperty.call(allProps, key)) {
    props.deleteProperty(key);
    delete allProps[key];
  }
}

function pruneOldPropertiesIfNeeded_(props, allProps) {
  const keys = Object.keys(allProps);
  const seenEntries = [];
  let totalBytes = 0;

  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    const v = String(allProps[k] || '');
    const entryBytes = utf8ByteLength_(k) + utf8ByteLength_(v);
    totalBytes += entryBytes;

    if (k.indexOf(SEEN_KEY_PREFIX) === 0) {
      seenEntries.push({ key: k, ts: parseSeenTimestampSec_(v), bytes: entryBytes });
    }
  }

  if (seenEntries.length <= MAX_SEEN_KEYS && totalBytes <= MAX_PROPS_BYTES) {
    return 0;
  }

  // إزالة مفاتيح fail_ الخاصة بملفات أصبحت seen_ بالفعل لتقليص الاستهلاك أولاً
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    if (k.indexOf(FAIL_KEY_PREFIX) === 0) {
      const fileId = k.slice(FAIL_KEY_PREFIX.length);
      if (Object.prototype.hasOwnProperty.call(allProps, SEEN_KEY_PREFIX + fileId)) {
        const removedBytes = utf8ByteLength_(k) + utf8ByteLength_(allProps[k]);
        props.deleteProperty(k);
        delete allProps[k];
        totalBytes -= removedBytes;
      }
    }
  }

  // فرز الأقدم أولاً
  seenEntries.sort(function (a, b) {
    if (a.ts !== b.ts) {
      return a.ts - b.ts;
    }
    return a.key < b.key ? -1 : (a.key > b.key ? 1 : 0);
  });

  let pruned = 0;
  let remainingSeen = seenEntries.length;
  for (let i = 0; i < seenEntries.length; i++) {
    if (remainingSeen <= PRUNE_TARGET_KEYS && totalBytes <= PRUNE_TARGET_BYTES) {
      break;
    }
    const entry = seenEntries[i];
    props.deleteProperty(entry.key);
    delete allProps[entry.key];
    totalBytes -= entry.bytes;
    remainingSeen--;
    pruned++;
  }

  if (pruned > 0) {
    Logger.log('🧹 تم تقليم %s مفتاح seen_ قديم للحفاظ على حصة PropertiesService (المتبقي: %s | الحجم التقريبي: %s بايت).', pruned, remainingSeen, totalBytes);
  }
  return pruned;
}

function ensurePdfExtension_(fileName) {
  const clean = String(fileName || 'document').trim();
  if (/\.pdf$/i.test(clean)) {
    return clean;
  }
  return clean.replace(/\.(docx?|pptx?|gdoc|gslides)$/i, '') + '.pdf';
}

function stripFileExtension_(fileName) {
  return String(fileName || '').replace(/\.[a-z0-9]{1,5}$/i, '');
}
