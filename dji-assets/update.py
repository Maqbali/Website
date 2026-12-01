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


def translate(items):
    ar, unknown = [], []
    for item in items:
        key = ' '.join(item.split()).lower().rstrip('.')
        known = TRANSLATIONS.get(key)
        required = re.fullmatch(r'added features require dji fly (v\d+\.\d+\.\d+) or later', key)
        if required:
            known = f'تتطلب الميزات المضافة DJI Fly {required.group(1)} أو إصدارًا أحدث.'
        if known:
            ar.append(known)
        else:
            unknown.append(item)
    return ar, unknown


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
        ar, unknown = translate(items)
        if notes_heading:
            remarks = bullet_items(rest[notes_heading.end():])
            # Retain relevant release cautions with translations where known.
            ar2, unknown2 = translate(remarks)
            ar += ar2
            unknown += unknown2
        entries.append({'version':version,'date':release_date,'notes_ar':ar,'notes_untranslated':unknown,'source_url':source_url})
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
    if not args.dry_run:
        temp=data_path.with_suffix('.json.tmp')
        temp.write_text(json.dumps(new_data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        temp.replace(data_path)
    for d in updated:
        print(d['id'],d['status'],d['releases'][0]['version'] if d['releases'] else 'no release')
    return 1 if any(d['status']=='error' for d in updated) else 0

if __name__=='__main__':
    raise SystemExit(main())
