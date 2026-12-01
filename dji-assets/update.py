#!/usr/bin/env python3
"""Read DJI's published release-note documents, never firmware packages.

All requests go to official DJI hosts. The PDF is parsed in memory and not
stored or served. Unknown text is retained, clearly labelled untranslated.
"""
from __future__ import annotations
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from html import unescape
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote
from urllib.request import Request, build_opener, HTTPRedirectHandler
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
VERSION = re.compile(r'v?\d{1,3}(?:\.\d{1,6}){2,3}', re.I)
DATE = re.compile(r'Date\s*[:：]\s*(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})', re.I)
AIRCRAFT = re.compile(r'Aircraft\s+Firmware\s*[:：]\s*(v?\d{1,3}\.\d{1,3}\.\d{1,6})', re.I)
CAMERA = re.compile(r'(?m)^\s*Firmware\s+Version\s*[:：]\s*(v?\d{1,3}(?:\.\d{1,6}){3})(?![\d.])', re.I)
WHAT_NEW = re.compile(r'What[’\'‘`]?s\s+New\s*[?:：]?', re.I)
NOTES = re.compile(r'(?m)^\s*Notes\s*[:：]?', re.I)
URL_PATTERN = re.compile(r'(?:https?:)?//[^\s<>"\'`\\,;]+?\.pdf(?:\?[^\s<>"\'`\\,;]*)?', re.I)
BULLET = re.compile(r'(?m)^\s*[•●▪◦\uf0b7\-–]\s*')
MAX_HTML = 12 * 1024 * 1024
MAX_PDF = 8 * 1024 * 1024

TRANSLATIONS = {
    'fixed some known issues': 'إصلاح بعض المشكلات المعروفة.',
    'improved zoom smoothness for more natural zooming effects when recording videos': 'تحسين سلاسة التقريب أثناء تسجيل الفيديو.',
    'improved the image quality in video mode for backlit scenes': 'تحسين جودة الفيديو في المشاهد ذات الإضاءة الخلفية.',
    'optimized the interactive interface layout for improved user experience': 'تحسين ترتيب الواجهة لتسهيل الاستخدام.',
    'fixed known issues': 'إصلاح بعض المشكلات المعروفة.',
    'added support for the propeller guard': 'إضافة دعم واقي المراوح.',
    'optimized the low battery rth strategy': 'تحسين آلية العودة التلقائية عند انخفاض البطارية.',
    'added mastershots': 'إضافة MasterShots.',
    'added 48mm med-tele mode to video mode': 'إضافة وضع تصوير الفيديو المقرب 48 مم.',
    'added shooting scenes such as standard and cycling to omnidirectional activetrack, and optimized the overall performance': 'إضافة مشاهد تتبع Standard وCycling وتحسين أداء ActiveTrack.',
    'improved low-light performance in 50mp photo mode': 'تحسين أداء الصور بدقة 50 ميجابكسل في الإضاءة المنخفضة.',
    'improved quicktransfer speed and stability': 'تحسين سرعة واستقرار QuickTransfer.',
    'added support for entering quicktransfer mode by pressing the side button on the aircraft': 'إتاحة تفعيل QuickTransfer من زر الطائرة الجانبي.',
    'camera settings will be reset after firmware update, check the camera settings in dji fly': 'تُعاد ضبط إعدادات الكاميرا بعد التحديث؛ راجعها في DJI Fly.',
    'if update fails, restart aircraft, remote controller, and dji fly or dji assistant 2 (consumer drones series), and retry': 'عند فشل التحديث، أعد تشغيل الطائرة وجهاز التحكم وتطبيق DJI Fly أو DJI Assistant 2 ثم حاول مجددًا.',
}


# Reviewed translations of the current Osmo Pocket 4 release notes.
# Keys are exact extracted source text after normalizing whitespace and case.
POCKET_TRANSLATIONS = {
    "Improved video quality at 2x and 4x zoom for videos recorded at 30 fps or lower, enhancing detail and further reducing noise.": "تحسين جودة الفيديو عند التقريب 2x و4x للفيديوهات المسجلة بمعدل 30 إطارًا في الثانية أو أقل، مع تعزيز التفاصيل وتقليل التشويش.",
    "When powered off, the camera can be connected to a computer or an OTG -compatible phone with a USB cable in USB mode to manage came ra footage.": "عند إيقاف تشغيل الكاميرا، يمكن توصيلها بالكمبيوتر أو بهاتف يدعم OTG باستخدام كابل USB في وضع USB لإدارة المقاطع المصورة.",
    "When the camera is powered off and enters sleep mode, you can preview and download footage using the latest DJI Mimo app.": "عند إيقاف تشغيل الكاميرا ودخولها وضع السكون، يمكن معاينة المقاطع وتنزيلها باستخدام أحدث إصدار من تطبيق DJI Mimo.",
    "Added support for Auto Media Transfer on HarmonyOS. Newly captured photos and videos can be automatically transferred to your mobile device album after the camera powers off; newly captured photos can also be instantly transferred to your mobile device album. For a more stable experience, it is recommended to pair the camera with a mobile device running HarmonyOS 7.0 or later, and to ensure t he camera battery is above 15%.": "إضافة دعم النقل التلقائي للوسائط (Auto Media Transfer) على HarmonyOS. يمكن نقل الصور والفيديوهات الملتقطة حديثًا تلقائيًا إلى ألبوم الهاتف بعد إيقاف تشغيل الكاميرا، كما يمكن نقل الصور الجديدة فورًا. ولتجربة أكثر استقرارًا، يُوصى باقتران الكاميرا بجهاز يعمل بنظام HarmonyOS 7.0 أو أحدث، والتأكد من أن شحن بطارية الكاميرا يتجاوز 15%.",
    "Added an ActiveTrack option to the single -press and double-press functions of the Custom Button.": "إضافة خيار ActiveTrack إلى وظيفتي الضغط مرة واحدة والضغط مرتين على الزر المخصص.",
    "Updated the D-Log to Rec.709 and D-Log to Rec.709 vivid LUT files to v2.0, improving the accuracy and consistency of color repr oduction.": "تحديث ملفات LUT من D-Log إلى Rec.709 ومن D-Log إلى Rec.709 Vivid إلى الإصدار v2.0، لتحسين دقة إعادة إنتاج الألوان واتساقها.",
    "Optimized the interaction experience and image quality in certain scenarios.": "تحسين تجربة الاستخدام وجودة الصورة في بعض حالات التصوير.",
    "Added HDR 10-bit color mode, supporting 10-bit high dynamic range video capture. Play back footage on a device that supports high dynamic range display for the best viewing experience.": "إضافة وضع ألوان HDR بعمق 10 بت لتسجيل فيديو بمدى ديناميكي عالٍ. للحصول على أفضل تجربة مشاهدة، شغّل المقاطع على جهاز يدعم عرض HDR.",
    "Added support for HDR Enhancement in Photo mode. Play back footage on a device that supports high dynamic range display for the best viewing experience.": "إضافة دعم تحسين HDR في وضع الصور. للحصول على أفضل تجربة مشاهدة، اعرض المحتوى على جهاز يدعم المدى الديناميكي العالي.",
    "Added a D-Log 10-bit color mode for slow motion.": "إضافة وضع ألوان D-Log بعمق 10 بت للتصوير بالحركة البطيئة.",
    "Added joystick support for 45° diagonal gimbal movement.": "إضافة دعم تحريك مثبت الكاميرا قطريًا بزاوية 45° بواسطة عصا التحكم.",
    "Added Camera Cloud Service, supporting uploading camera files to cloud storage. The supported cloud services vary depending on country/region and mobile device type. Currently supported services include Google Drive, OneDrive, and the user's own NAS. Supported service s may be adjusted in future updates.": "إضافة خدمة التخزين السحابي للكاميرا (Camera Cloud Service) لرفع ملفاتها إلى التخزين السحابي. تختلف الخدمات المدعومة بحسب البلد أو المنطقة ونوع الجهاز المحمول، وتشمل حاليًا Google Drive وOneDrive ووحدة NAS الخاصة بالمستخدم. وقد تتغير الخدمات المدعومة في التحديثات القادمة.",
    "Added support for Frame Tracking. The camera automatically matches and selects an ActiveTrack subject. When the subject frame turns yellow, press the joystick once to start tracking while maintaining the current composition.": "إضافة دعم تتبع الإطار (Frame Tracking). تختار الكاميرا تلقائيًا هدفًا مناسبًا لتقنية ActiveTrack. عند تحول إطار الهدف إلى اللون الأصفر، اضغط عصا التحكم مرة واحدة لبدء التتبع مع الحفاظ على تكوين اللقطة الحالي.",
    "Added support for automatic brightness and color temperature adjustment for the fill light. When enabled, brightness and color temperature automatically adapt to the current scene without frequent manual adjustments.": "إضافة دعم الضبط التلقائي لسطوع إضاءة التعبئة ودرجة حرارتها اللونية. عند تفعيله، يتكيف السطوع ودرجة حرارة اللون تلقائيًا مع المشهد دون الحاجة إلى تعديلات يدوية متكررة.",
    "Added a press-and-hold setting for the Custom Button. Press and hold the Custom Button to zoom out or open the custom settings menu.": "إضافة إعداد الضغط المطول للزر المخصص، بحيث يمكن الضغط عليه مطولًا للتقريب إلى الخارج أو فتح قائمة الإعدادات المخصصة.",
    "Added a virtual custom button in portrait mode, supporting single press, double press, triple press, and press and hold action, which can be customized in t he settings.": "إضافة زر مخصص افتراضي في وضع التصوير العمودي، يدعم الضغط مرة أو مرتين أو ثلاث مرات والضغط المطول، مع إمكانية تخصيص وظائفه في الإعدادات.",
    "Added support for the Osmo FrameTap remote controller, allowing free adjustment of gimbal direction and composition for remote recording.": "إضافة دعم جهاز التحكم عن بُعد Osmo FrameTap لضبط اتجاه مثبت الكاميرا وتكوين اللقطة بحرية أثناء التسجيل عن بُعد.",
    "Added mode memory to Smart Gimbal Mode. After restarting the camera, it will stay in the last selected smart gimbal mode.": "إضافة حفظ الوضع في Smart Gimbal Mode، بحيث تحتفظ الكاميرا بآخر وضع ذكي للمثبت بعد إعادة تشغيلها.",
    "Added zoom to Smart Gimbal Mode. During tracking, push the joystick, or press, double press, or press and hold the button to zoom.": "إضافة التقريب إلى Smart Gimbal Mode. أثناء التتبع، يمكن تحريك عصا التحكم أو الضغط على الزر مرة واحدة أو مرتين أو الضغط عليه مطولًا للتحكم بالتقريب.",
    "Added support for Direct Transfer to Huawei Devices. You can select footage directly on the camera playback screen and transfer it to Huawei devices with one tap. Ensure the mobile device supports HarmonyOS 6.1 or later, and enable Everyone in Huawei Share before sharing for the first time.": "إضافة دعم النقل المباشر إلى أجهزة Huawei. يمكن اختيار المقاطع مباشرةً من شاشة تشغيل الكاميرا ونقلها إلى أجهزة Huawei بضغطة واحدة. تأكد من دعم الهاتف لنظام HarmonyOS 6.1 أو أحدث وتفعيل خيار الجميع (Everyone) في Huawei Share قبل المشاركة للمرة الأولى.",
    "Added support for linking the DJI Mic Mini 2 transmitter to Osmo Pocket 4 for audio recording.": "إضافة دعم ربط مرسل DJI Mic Mini 2 بكاميرا Osmo Pocket 4 لتسجيل الصوت.",
    "Added support to set the Press & Hold Joystick function to Lock Gimbal or Lock Camera Direction in system settings. When Lock Gimbal is selected, the gimbal can move with your hand.": "إضافة إمكانية تعيين وظيفة الضغط المطول على عصا التحكم إلى قفل المثبت (Lock Gimbal) أو قفل اتجاه الكاميرا (Lock Camera Direction) من إعدادات النظام. عند اختيار قفل المثبت، يمكن أن يتحرك المثبت مع حركة اليد.",
    "Press and hold the Zoom Button to continuously zoom in.": "اضغط مطولًا على زر التقريب لزيادة التقريب بصورة مستمرة.",
    "Optimized gimbal responsiveness in Photo mode for smoother tracking, making it easier to frame and capture the moment without affecting gimbal stabilization.": "تحسين استجابة مثبت الكاميرا في وضع الصور لتتبع أكثر سلاسة، مما يسهل تكوين اللقطة والتقاط اللحظة دون التأثير في ثبات المثبت.",
    "Improved image quality in certain scenarios.": "تحسين جودة الصورة في بعض حالات التصوير.",
    "Added support for burst shooting to SuperPhoto mode. Quickly press the shutter/record button for multiple times for bursting shooting, allowing to capture highlight moments easily. After shooting, wait until saving is complete.": "إضافة دعم التصوير المتتابع إلى وضع SuperPhoto. اضغط زر الغالق أو التسجيل بسرعة عدة مرات لالتقاط اللحظات المهمة بسهولة. بعد التصوير، انتظر حتى يكتمل الحفظ.",
    "Added support for Live Photos in Standard Photo mode. When enabled, you can capture live photos in the camera and quickly export them to your mobile device using DJI Mimo.": "إضافة دعم Live Photos في وضع الصور العادي. عند تفعيله، يمكن التقاط الصور الحية بالكاميرا وتصديرها سريعًا إلى الهاتف عبر DJI Mimo.",
    "Added support for automatic Low-Light Image Enhancement in Video mode (only available for 30 fps and below). When enabled, the camera will automatically detect low-light environment and switch to low-light mode, helping to improve image brightness and reduce noise. This feature is enabled by default and can be disabled in shooting settings.": "إضافة دعم التحسين التلقائي للصورة في الإضاءة المنخفضة في وضع الفيديو (متاح عند 30 إطارًا في الثانية أو أقل فقط). عند تفعيله، تكتشف الكاميرا الإضاءة المنخفضة تلقائيًا وتنتقل إلى الوضع المناسب لتحسين سطوع الصورة وتقليل التشويش. الميزة مفعّلة افتراضيًا ويمكن تعطيلها من إعدادات التصوير.",
    "Added a second page settings to the Control Center. Swipe down to open Control Center, then swipe left to view it.": "إضافة صفحة ثانية للإعدادات في مركز التحكم. اسحب لأسفل لفتح مركز التحكم، ثم اسحب إلى اليسار لعرض الصفحة الثانية.",
}
# Shared official safety/compatibility note blocks, preserving each version variant.
_TROUBLE_EN = "1. If the update fails, follow the steps for troubleshooting. a. Restart Osmo Pocket 4 and DJI Mimo. b. Enable Wi-Fi and Bluetooth on the mobile device. c. Connect Osmo Pocket 4 to DJI Mimo and try the update again. Contact DJI Support if the update fails again."
_TROUBLE_AR = "1. عند فشل التحديث: أعد تشغيل Osmo Pocket 4 وDJI Mimo، ثم فعّل Wi-Fi وBluetooth في الهاتف، ووصل الكاميرا بتطبيق DJI Mimo وأعد محاولة التحديث. تواصل مع دعم DJI إذا تكرر الفشل."
_ACCESS_EN = "2. Accessory updates: a. Once connected to the camera, the battery handle and fill light will be updated together with the camera firmware. A prompt will appear on the camera screen when the update is complete. Do not remove the accessories until the update completes. b. Connect Osmo FrameTap remote controller to DJI Mimo to update its firmware. The remote controller does not support simultaneous connections to a mobile device and Osmo Pocket 4."
_ACCESS_AR = "2. تحديث الملحقات: عند توصيل مقبض البطارية وإضاءة التعبئة بالكاميرا، يتم تحديثهما مع برنامج الكاميرا الثابت. يظهر إشعار على الشاشة عند اكتمال التحديث؛ لا تفصل الملحقات قبل اكتماله. لتحديث برنامج جهاز التحكم Osmo FrameTap، وصّله بتطبيق DJI Mimo. لا يدعم جهاز التحكم الاتصال بالهاتف والكاميرا في وقت واحد."
_MIC_EN = "When using with DJI Mic series, make sure the transmitter is updated to the latest compatible version:"
_MIC_AR = "عند استخدام سلسلة DJI Mic، تأكد من تحديث المرسل إلى أحدث إصدار متوافق:"
_MIC_COMMON = [('DJI Mic Mini 2 Transmitter','v02.03.17.00'),('DJI Mic 3 Transmitter','v02.00.11.01'),('DJI Mic Mini Transmitter','v01.01.00.56'),('DJI Mic 2 Transmitter','v04.05.01.11')]
def _mic_block(num, versions):
    en = f'{num}. {_MIC_EN} ' + ' '.join(f'{name}: {version} or above' for name, version in versions)
    ar = f'{num}. {_MIC_AR} ' + '؛ '.join(f'{name.replace(" Transmitter", "")}: {version} أو أحدث' for name, version in versions) + '.'
    return en, ar
_mic_en, _mic_ar = _mic_block(3,_MIC_COMMON)
POCKET_TRANSLATIONS[_TROUBLE_EN+' '+_ACCESS_EN+' Disconnect Osmo Pocket 4 before updating. '+_mic_en] = _TROUBLE_AR+' '+_ACCESS_AR+' افصل Osmo Pocket 4 قبل التحديث. '+_mic_ar
POCKET_TRANSLATIONS[_TROUBLE_EN+' '+_ACCESS_EN] = _TROUBLE_AR+' '+_ACCESS_AR
_earlier = [(n,'v02.00.10.01' if n=='DJI Mic 3 Transmitter' else v) for n,v in _MIC_COMMON]
for _versions in (_earlier,_earlier[1:]):
    _en,_ar = _mic_block(2,_versions)
    POCKET_TRANSLATIONS[_TROUBLE_EN+' '+_en] = _TROUBLE_AR+' '+_ar
TRANSLATIONS.update({' '.join(k.split()).lower().rstrip('.'): v for k,v in POCKET_TRANSLATIONS.items()})


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def official(url):
    try:
        p = urlsplit(url)
        h = (p.hostname or '').lower()
        return p.scheme == 'https' and p.username is None and p.password is None and p.port in (None, 443) and (h == 'dji.com' or h.endswith('.dji.com') or h == 'djicdn.com' or h.endswith('.djicdn.com'))
    except (ValueError, UnicodeError):
        return False


def log_url(url):
    # Do not expose credentials, query tokens, or fragments in Actions logs.
    try:
        p = urlsplit(url)
        host = p.hostname or '(no host)'
        port = f':{p.port}' if p.port is not None else ''
        return repr(f'{p.scheme}://{host}{port}{p.path[:250]}')
    except (ValueError, UnicodeError):
        return '(invalid URL)'


def redirect_target(base, location):
    target = urljoin(base, location)
    p = urlsplit(target)
    # Some regional redirects may emit HTTP links. Never request HTTP:
    # upgrade only a credential-free, default-port official DJI URL to HTTPS.
    if p.scheme == 'http' and p.username is None and p.password is None and p.port in (None, 80):
        upgraded = urlunsplit(('https', p.hostname or '', p.path, p.query, ''))
        if official(upgraded):
            print(f'HTTPS upgrade: {log_url(target)} -> {log_url(upgraded)}', file=sys.stderr)
            target = upgraded
    if not official(target):
        raise ValueError(f'Non-DJI redirect refused: {log_url(base)} -> {log_url(target)}')
    return target


class OfficialRedirect(HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = redirect_target(req.full_url, newurl)
        print(f'Official redirect HTTP {code}: {log_url(req.full_url)} -> {log_url(target)}', file=sys.stderr)
        return super().redirect_request(req, fp, code, msg, headers, target)


OPENER = build_opener(OfficialRedirect())


def get(url, maximum):
    if not official(url):
        raise ValueError(f'Non-official URL refused: {log_url(url)}')
    # Retry only temporary transport/server problems; do not retry a rejected
    # redirect, permanent HTTP error, or invalid response.
    for attempt in range(2):
        req = Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (compatible; Maqbali-DJI-Release-Monitor/1.1)',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept': 'application/pdf,*/*;q=0.8' if maximum == MAX_PDF else 'text/html,application/xhtml+xml,*/*;q=0.8',
        })
        try:
            with OPENER.open(req, timeout=15) as response:
                final = response.geturl()
                if not official(final):
                    raise ValueError(f'Non-official response refused: {log_url(final)}')
                data = response.read(maximum + 1)
                if len(data) > maximum:
                    raise ValueError('Source exceeds size limit')
                print(f'HTTP {response.status}: {log_url(final)} ({len(data)} bytes)', file=sys.stderr)
                return data, final
        except HTTPError as exc:
            retryable = exc.code in (408, 429, 500, 502, 503, 504)
            exc.close()
            if attempt or not retryable:
                raise ValueError(f'HTTP {exc.code} at {log_url(exc.url)}') from None
        except (URLError, TimeoutError, ConnectionError) as exc:
            if attempt:
                raise
        print(f'Temporary connection error; retrying once: {log_url(url)}', file=sys.stderr)
        time.sleep(1)


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []
    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and (key in ('href','data-href','data-url','src') or '.pdf' in value.lower()):
                self.urls.append(value)


def discover_links(html, page_url, filename, filename_pattern=None):
    # Covers normal anchors and PDF URLs inside the page's serialized JSON.
    html = unescape(html).replace('\\/', '/').replace('\\u002F', '/').replace('\\u002f', '/').replace('\\u0026','&').replace('\\u003A', ':').replace('\\u003a', ':')
    parser = Links()
    parser.feed(html)
    candidates = set()
    for raw in [*parser.urls, *URL_PATTERN.findall(html)]:
        try:
            url = urljoin(page_url, raw.strip())
            path = unquote(urlsplit(url).path)
            basename = path.rsplit('/', 1)[-1]
            if official(url) and (basename.casefold() == filename.casefold() or (filename_pattern and re.fullmatch(filename_pattern, basename, re.I))):
                candidates.add(url)
        except (ValueError, UnicodeError):
            continue
    def key(url):
        dates = re.findall(r'(?<!\d)(20\d{6})(?!\d)', urlsplit(url).path)
        return (max(dates, default=''), url)
    return sorted(candidates, key=key, reverse=True)


def version_key(value):
    if not VERSION.fullmatch(value):
        raise ValueError('Invalid firmware version')
    return tuple(int(x) for x in value.lower().removeprefix('v').split('.'))


def bullet_items(body):
    body = body.replace('\u00ad','').strip()
    # PDF footers may be emitted before or after the actual page body.
    body = re.split(r'(?im)^\s*(?:https?://|Copyright\s*©|DJI\s+(?:Mini\s+5\s+Pro|Osmo\s+Pocket\s+4)\s+Release\s+Notes)', body, maxsplit=1)[0]
    chunks = BULLET.split(body)
    return [' '.join(chunk.split()) for chunk in chunks if chunk.strip() and not chunk.strip().isdigit()]


def text_key(item):
    return ' '.join(item.split()).lower().rstrip('.')


def known_translation(item):
    key = text_key(item)
    known = TRANSLATIONS.get(key)
    required = re.fullmatch(r'added features require dji fly (v\d+\.\d+\.\d+) or later', key)
    if required:
        known = f'تتطلب الميزات المضافة DJI Fly {required.group(1)} أو إصدارًا أحدث.'
    return known


def translate(items):
    # Fast deterministic pass; model inference is separate from PDF parsing.
    ar, unknown = [], []
    for item in items:
        known = known_translation(item)
        (ar if known else unknown).append(known if known else item)
    return ar, unknown


class LocalTranslator:
    """Run the installed English-to-Arabic Argos model, never a remote API."""
    def __init__(self):
        self.engine = None
        self.attempted = False

    def __call__(self, text):
        if not self.attempted:
            self.attempted = True
            if os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('DJI_LOCAL_TRANSLATOR_READY') != '1':
                print('WARNING: Local model preparation did not succeed; untranslated source retained.', file=sys.stderr)
                return None
            # Set before importing Argos; the setup step downloads the model only.
            os.environ['ARGOS_MODEL_PROVIDER'] = 'OPENNMT'
            os.environ['ARGOS_DEVICE_TYPE'] = 'cpu'
            os.environ['ARGOS_CHUNK_TYPE'] = 'MINISBD'
            try:
                import argostranslate.translate as at
                langs = at.get_installed_languages()
                en = next(x for x in langs if x.code == 'en')
                ar = next(x for x in langs if x.code == 'ar')
                self.engine = en.get_translation(ar)
            except Exception as exc:
                print(f'WARNING: Local translation model unavailable: {type(exc).__name__}: {exc}', file=sys.stderr)
        if self.engine is None:
            return None
        # Repair known PDF extraction breaks before machine translation.
        clean = text
        for bad, good in [('came ra','camera'),('t he','the'),('repr oduction','reproduction'),('service s','services'),('OTG -','OTG-'),('single -','single-')]:
            clean = clean.replace(bad, good)
        # MiniSBD handles sentence boundaries; retain long note blocks in full.
        try:
            result = self.engine.translate(clean).strip()
        except Exception as exc:
            print(f'WARNING: Local translation failed: {type(exc).__name__}: {exc}', file=sys.stderr)
            return None
        # Reject missing Arabic text, or changes to version/number tokens.
        digits = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹','01234567890123456789')
        nums = lambda value: set(re.findall(r'\d+(?:\.\d+)*', value.translate(digits)))
        if not re.search(r'[\u0621-\u064a]', result) or not nums(clean).issubset(nums(result)):
            print('WARNING: Local translation failed Arabic/numeric validation; source retained.', file=sys.stderr)
            return None
        return result


def apply_translations(data, old_data, engine=None):
    # Persist exact source->Arabic pairs in the same JSON; reuse on every scan.
    # Run after all devices finish fetching; no concurrent model initialization.
    memory = {}
    for device in old_data.get('devices', []):
        for release in device.get('releases', []):
            for source, arabic in release.get('translation_memory', {}).items():
                if isinstance(source, str) and isinstance(arabic, str) and arabic.strip():
                    memory[text_key(source)] = arabic
    engine = engine if engine is not None else LocalTranslator()
    pending = 0
    for device in data['devices']:
        for release in device.get('releases', []):
            # For older records without raw source, preserve existing Arabic and
            # translate only the remaining originals. Freshly parsed records have
            # the full English source, so their ordering is preserved exactly.
            full = release.get('notes_original')
            items = full if isinstance(full, list) else release.get('notes_untranslated', [])
            ar = [] if isinstance(full, list) else list(release.get('notes_ar', []))
            unknown = []
            saved = dict(release.get('translation_memory', {}))
            for item in items:
                key = text_key(item)
                arabic = known_translation(item) or memory.get(key)
                if not arabic:
                    arabic = engine(item)
                if arabic:
                    ar.append(arabic)
                    saved[item] = arabic
                    memory[key] = arabic
                else:
                    unknown.append(item)
            release['notes_ar'] = ar
            release['notes_untranslated'] = unknown
            if saved:
                release['translation_memory'] = saved
            pending += len(unknown)
    print(f'Local translation: {pending} source note(s) still untranslated.')
    return pending


def parse_pages(pages, device, source_url):
    if not official(source_url) or not unquote(urlsplit(source_url).path).lower().endswith('.pdf'):
        raise ValueError('Invalid official notes source')
    pages = list(pages)
    if not pages or len(pages) > 100:
        raise ValueError('Unexpected PDF page count')
    name_pattern = re.compile(r'\s+'.join(re.escape(w) for w in device['name'].split()) + r'\s+Release\s+Notes', re.I)
    version_pattern = CAMERA if device.get('version_field') == 'camera' else AIRCRAFT
    if not name_pattern.search(pages[0]):
        raise ValueError('Wrong model or document title')
    entries = []
    for index, page in enumerate(pages):
        d = DATE.search(page)
        v = version_pattern.search(page)
        if not d and not v:
            # Permit continuation pages only after an identifiable release.
            if index == 0 or WHAT_NEW.search(page):
                raise ValueError('Unrecognized release page')
            continue
        if not d or not v:
            raise ValueError('Incomplete date/version in release notes')
        release_date = date(*map(int, d.groups())).isoformat()
        if release_date > datetime.now(timezone.utc).date().isoformat():
            raise ValueError('Future release date')
        version = 'v' + v.group(1).lower().removeprefix('v')
        version_key(version)
        w = WHAT_NEW.search(page)
        if not w:
            raise ValueError('Missing change information')
        rest = page[w.end():]
        notes_heading = NOTES.search(rest)
        items = bullet_items(rest[:notes_heading.start()] if notes_heading else rest)
        if not items:
            raise ValueError('Empty change information')
        original = list(items)
        ar, unknown = translate(items)
        if notes_heading:
            remarks = bullet_items(rest[notes_heading.end():])
            # Retain relevant release cautions with translations where known.
            original.extend(remarks)
            ar2, unknown2 = translate(remarks)
            ar += ar2
            unknown += unknown2
        entries.append({'version':version,'date':release_date,'notes_ar':ar,'notes_untranslated':unknown,'notes_original':original,'source_url':source_url})
    if not entries:
        raise ValueError('No usable release records')
    if len({version_key(x['version']) for x in entries}) != len(entries):
        raise ValueError('Duplicate firmware version in source')
    return sorted(entries, key=lambda e:(version_key(e['version']),e['date']), reverse=True)


def read_pdf(data, device, source_url):
    if not data.startswith(b'%PDF-'):
        raise ValueError('Not a PDF document')
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted or len(reader.pages) > 100:
        raise ValueError('Unexpected PDF format')
    return parse_pages([p.extract_text(extraction_mode='layout') or '' for p in reader.pages], device, source_url)


def retrieve(device):
    urls = set()
    errors = []
    for page in device['discovery_urls']:
        try:
            raw, final = get(page, MAX_HTML)
            discovered = discover_links(raw.decode('utf-8', errors='replace'), final, device['pdf_filename'], device.get('pdf_filename_pattern'))
            if not discovered:
                raise ValueError('No matching English release notes found')
            print(f'{log_url(final)}: {len(discovered)} matching release-note link(s)', file=sys.stderr)
            urls.update(discovered)
        except Exception as exc:
            errors.append(f'{page}: {exc}')
    records = []
    for url in sorted(urls, key=lambda u: (max(re.findall(r'(?<!\d)(20\d{6})(?!\d)', urlsplit(u).path), default=''), u), reverse=True)[:12]:
        try:
            data, final = get(url, MAX_PDF)
            records.extend(read_pdf(data, device, final))
        except Exception as exc:
            errors.append(f'{url}: {exc}')
    for error in errors:
        print(error, file=sys.stderr)
    if not records:
        raise ValueError('No official release notes could be read')
    # Prefer the newest valid document; merge any historical versions found.
    records.sort(key=lambda e:(version_key(e['version']),e['date']),reverse=True)
    merged = {}
    for r in records:
        k = version_key(r['version'])
        if k in merged and merged[k]['date'] != r['date']:
            raise ValueError('Conflicting official dates for one firmware version')
        merged.setdefault(k,r)
    return list(merged.values())


def check_device(old, device, fetcher=retrieve, timestamp=None):
    stamp = timestamp or now_utc()
    result = copy.deepcopy(old)
    result.update(id=device['id'], name=device['name'], category=device['category'], official_url=device['official_url'], last_attempt_at=stamp)
    try:
        found = fetcher(device)
        if not found:
            raise ValueError('Empty result')
        found = sorted(found,key=lambda e:version_key(e['version']),reverse=True)
        previous = sorted(old.get('releases',[]),key=lambda e:version_key(e['version']),reverse=True)
        latest = version_key(found[0]['version'])
        prev_latest = version_key(previous[0]['version']) if previous else None
        if prev_latest is not None and (latest < prev_latest or (latest > prev_latest and found[0]['date'] < previous[0]['date'])):
            raise ValueError('Source is older than the saved release or has an inconsistent date')
        combined = {version_key(r['version']):r for r in previous}
        for r in found:
            k = version_key(r['version'])
            if k in combined and combined[k]['date'] != r['date']:
                raise ValueError('Existing version has a conflicting date')
            combined[k] = r
        # First successful scan establishes a baseline, not a newly released update.
        new = prev_latest is not None and latest > prev_latest
        result.update(status='updated' if new else 'ok',last_success_at=stamp,releases=[combined[k] for k in sorted(combined,reverse=True)])
        if new:
            result['latest_detected_at']=stamp
    except Exception as exc:
        print(f"{device['id']}: {exc}",file=sys.stderr)
        result['status']='error'
    return result


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dry-run', action='store_true', help='Read sources without changing firmware.json')
    args=ap.parse_args()
    config=json.loads((ROOT/'devices.json').read_text(encoding='utf-8'))
    data_path=ROOT/'firmware.json'
    data=json.loads(data_path.read_text(encoding='utf-8'))
    if data.get('schema_version') != 1:
        raise ValueError('Unexpected data schema')
    old={d['id']:d for d in data['devices']}
    def run_device(d):
        return check_device(old.get(d['id'],{'releases':[],'last_success_at':None,'latest_detected_at':None}),d)
    with ThreadPoolExecutor(max_workers=min(2, max(1, len(config['devices'])))) as executor:
        updated=list(executor.map(run_device, config['devices']))
    new_data={'schema_version':1,'devices':updated}
    apply_translations(new_data, data)
    if not args.dry_run:
        temp=data_path.with_suffix('.json.tmp')
        temp.write_text(json.dumps(new_data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        temp.replace(data_path)
    for d in updated:
        print(d['id'],d['status'],d['releases'][0]['version'] if d['releases'] else 'no release')
    return 1 if any(d['status']=='error' for d in updated) else 0

if __name__=='__main__':
    raise SystemExit(main())
