import re
from datetime import date
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup


CCTV_SEARCH_URL = 'https://search.cctv.com/search.php'
NDRC_SEARCH_URL = 'https://search.ndrc.gov.cn/s'
NDRC_API_URL = 'https://sogw.ndrc.gov.cn/apiservice/s'
NDRC_SEARCH_PAGE_URL = 'https://so.ndrc.gov.cn/s?q=1&database=&siteCode=bm04000007&qt=%E6%B2%B9%E4%BB%B7&ssl=1'
NDRC_WORD_TOKEN = 'ca4fe767210de6e014288386945094d7'
NDRC_SUID = '5342582767ca4cfb074c4af4d54583d3'
NDRC_TIMESTAMP = '1798750208437'
CCTV_HEADERS = {
    'User-Agent': 'Mozilla/5.0',
    'Accept': 'text/html,application/xhtml+xml',
}
_NDRC_OIL_CACHE = None


def _fetch(url, timeout=8):
    response = requests.get(url, headers=CCTV_HEADERS, timeout=timeout)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or 'utf-8'
    return response.text


def _extract_cctv_candidates(html):
    soup = BeautifulSoup(html, 'html.parser')
    candidates = {}
    for anchor in soup.find_all('a', href=True):
        href = anchor['href']
        if 'targetpage=' not in href:
            continue
        targetpage = parse_qs(urlparse(href).query).get('targetpage')
        if not targetpage:
            continue
        url = unquote(targetpage[0])
        container = anchor.find_parent('h3')
        if container:
            container = container.find_parent('div') or container
        else:
            container = anchor.find_parent('div') or anchor
        candidates[url] = container.get_text(' ', strip=True)
    return candidates


def _extract_ndrc_candidates(html):
    soup = BeautifulSoup(html, 'html.parser')
    candidates = {}
    for anchor in soup.find_all('a', href=True):
        href = anchor['href']
        url = urljoin('https://www.ndrc.gov.cn/', href)
        if 'ndrc.gov.cn' not in url:
            continue
        container = anchor.find_parent('li') or anchor.find_parent('div') or anchor
        candidates[url] = container.get_text(' ', strip=True)
    return candidates


def _extract_ndrc_token(html):
    match = re.search(
        r"initPubProperty\(\s*'bm04000007'.*?"
        r"'([0-9,]+)'\.replace\(/,/g,\s*\"\"\).*?"
        r"'([0-9a-f]{32})',\s*"
        r"'([0-9a-f]{32})',.*?"
        r"'https://sogw\.ndrc\.gov\.cn/apiservice/'.*?"
        r"'([0-9a-f]{32})'\s*\)",
        html,
        re.DOTALL,
    )
    if not match:
        return None
    return {
        'timestamp': match.group(1).replace(',', ''),
        'word_token': match.group(2),
        'tab_token': match.group(3),
        'suid': match.group(4),
    }


def _parse_status(title, body):
    text = f'{title}\n{body}'
    if (
        '临时调控' in text
        or '实施调控' in text
        or '继续实施调控' in text
        or '再次实施调控' in text
    ):
        return 'confirmed_temporary_control'
    if '不作调整' in text or '不作价格调整' in text:
        return 'confirmed_no_adjustment'
    if (
        '上调' in text
        or '下调' in text
        or '价格调整' in text
        or '按机制调整' in text
        or '价格按机制调整' in text
    ):
        return 'confirmed_adjustment'
    return 'pending'


def _parse_effective_time(title, body):
    text = f'{title}\n{body}'
    match = re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日(?:24时|24时起)', text)
    if match:
        from datetime import datetime, timedelta
        effective = datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
        ) + timedelta(days=1)
        return effective.strftime('%Y-%m-%dT00:00:00+08:00')
    match = re.search(r'自(\d{1,2})月(\d{1,2})日24时起', text)
    if match:
        year_match = re.search(r'(\d{4})年', text)
        if year_match:
            from datetime import datetime, timedelta
            effective = datetime(
                int(year_match.group(1)),
                int(match.group(1)),
                int(match.group(2)),
            ) + timedelta(days=1)
            return effective.strftime('%Y-%m-%dT00:00:00+08:00')
    return None


def _parse_change(text, keyword):
    match = re.search(rf'{keyword}[^。；，]*?(上调|下调)(\d+(?:\.\d+)?)元', text)
    if match:
        value = float(match.group(2))
        return -value if match.group(1) == '下调' else value
    return None


def _parse_standard_changes(text):
    match = re.search(
        r'汽、柴油[^。；]*每吨分别(?:上涨|下调)(\d+(?:\.\d+)?)元和(\d+(?:\.\d+)?)元',
        text,
    )
    if not match:
        return None, None
    direction = '下调' if '下调' in match.group(0) else '上涨'
    gasoline = float(match.group(1))
    diesel = float(match.group(2))
    if direction == '下调':
        gasoline = -gasoline
        diesel = -diesel
    return gasoline, diesel


def _parse_temporary_actual(text):
    match = re.search(r'调控后实际上调(\d+(?:\.\d+)?)', text)
    if match:
        value = float(match.group(1))
        return value, value
    return None, None


def _parse_official_description(text):
    actual = re.search(
        r'调控后实际上调(\d+(?:\.\d+)?)元.?(\d+(?:\.\d+)?)元',
        text,
    )
    if actual:
        return float(actual.group(1)), float(actual.group(2))
    standard = re.search(
        r'汽.{0,12}柴油.{0,40}分别(?:上调|下调|上涨)(\d+(?:\.\d+)?)元.?(\d+(?:\.\d+)?)元',
        text,
    )
    if standard:
        gasoline = float(standard.group(1))
        diesel = float(standard.group(2))
        if '下调' in standard.group(0):
            gasoline = -gasoline
            diesel = -diesel
        return gasoline, diesel
    equal = re.search(
        r'汽.{0,12}柴油.{0,40}均上涨(\d+(?:\.\d+)?)元',
        text,
    )
    if equal:
        value = float(equal.group(1))
        return value, value
    return None, None


def merge_official_rows(rows):
    if not rows:
        return {
            'status': 'pending',
            'source': '国家发改委官方公告',
            'announcement_url': None,
            'announcement_title': None,
            'effective_time': None,
            'gasoline_change': None,
            'diesel_change': None,
            'official_announcements': [],
            'selected_url': None,
            'error': None,
        }
    classified = []
    seen = set()
    for row in rows:
        title = row.get('title', '')
        body = row.get('description', '')
        url = row.get('url', '')
        key = (title, url)
        if key in seen:
            continue
        seen.add(key)
        role = classify_official_title(title)
        classified.append({
            'role': role,
            'title': title,
            'url': url,
            'description': body,
        })
    control = next((row for row in classified if row['role'] == 'control_explanation'), None)
    final = next((row for row in classified if row['role'] == 'final_adjustment'), None)
    standard = next((row for row in classified if row['role'] == 'standard_adjustment'), None)
    no_adjustment = next((row for row in classified if row['role'] == 'no_adjustment'), None)
    if control:
        status = 'confirmed_temporary_control'
        selected = final or control
    elif final:
        status = 'confirmed_adjustment'
        selected = final
    elif standard:
        status = 'confirmed_adjustment'
        selected = standard
    elif no_adjustment:
        status = 'confirmed_no_adjustment'
        selected = no_adjustment
    else:
        return {
            'status': 'pending',
            'source': '国家发改委官方公告',
            'announcement_url': None,
            'announcement_title': None,
            'effective_time': None,
            'gasoline_change': None,
            'diesel_change': None,
            'official_announcements': classified,
            'selected_url': None,
            'error': None,
        }
    amount_sources = [final, control, standard, selected]
    gasoline_change, diesel_change = None, None
    for amount_source in amount_sources:
        if amount_source:
            gasoline_change, diesel_change = _parse_official_description(amount_source['description'])
            if gasoline_change is not None:
                break
    if status == 'confirmed_no_adjustment':
        gasoline_change, diesel_change = None, None
    return {
        'status': status,
        'source': '国家发改委官方公告',
        'announcement_url': selected['url'],
        'announcement_title': selected['title'],
        'effective_time': _parse_effective_time(selected['title'], selected['description']),
        'gasoline_change': gasoline_change,
        'diesel_change': diesel_change,
        'official_announcements': classified,
        'selected_url': selected['url'],
        'error': None,
    }


def classify_official_title(title):
    if '临时调控' in title or '实施调控' in title or '继续实施调控' in title or '再次实施调控' in title:
        return 'control_explanation'
    if '不作调整' in title:
        return 'no_adjustment'
    if '按机制调整' in title:
        return 'standard_adjustment'
    if '国内成品油价格调整' in title or '国内成品油价格下调' in title:
        return 'final_adjustment'
    return 'other'


def get_ndrc_oil_announcements():
    global _NDRC_OIL_CACHE
    if _NDRC_OIL_CACHE is not None:
        return _NDRC_OIL_CACHE
    result = {}
    static_token = {
        'timestamp': NDRC_TIMESTAMP,
        'word_token': NDRC_WORD_TOKEN,
        'suid': NDRC_SUID,
    }
    token = static_token
    try:
        search_html = requests.get(
            NDRC_SEARCH_PAGE_URL,
            headers={'User-Agent': 'Mozilla/5.0'},
            timeout=8,
        ).text
        dynamic_token = _extract_ndrc_token(search_html)
        if dynamic_token:
            token = dynamic_token
    except requests.RequestException:
        pass
    token_candidates = [token]
    if token != static_token:
        token_candidates.append(static_token)
    for token_candidate in token_candidates:
        headers = {
            'Accept': 'application/json',
            'Origin': 'https://so.ndrc.gov.cn',
            'Referer': 'https://so.ndrc.gov.cn/',
            'User-Agent': 'Mozilla/5.0',
            'suid': token_candidate['suid'],
        }
        candidate_result = {}
        auth_failed = False
        for page in range(1, 27):
            data = {
                'siteCode': 'bm04000007',
                'tab': 'all',
                'timestamp': token_candidate['timestamp'],
                'wordToken': token_candidate['word_token'],
                'page': str(page),
                'pageSize': '20',
                'qt': '油价',
                'timeOption': '0',
                'sort': 'dateDesc',
                'keyPlace': '1',
                'fileType': '',
                'toolsStatus': '1',
            }
            try:
                response = requests.post(NDRC_API_URL, headers=headers, data=data, timeout=8)
                response.raise_for_status()
                payload = response.json()
            except (requests.RequestException, ValueError):
                break
            if payload.get('code') != 0:
                auth_failed = payload.get('code') == 'AUTH_NO'
                break
            rows = (
                payload.get('data', {})
                .get('search', {})
                .get('searchResult', {})
                .get('resultList', [])
            )
            for row in rows:
                doc_date = row.get('docDate')
                if isinstance(doc_date, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', doc_date):
                    candidate_result.setdefault(doc_date, []).append({
                        'title': row.get('title', ''),
                        'url': row.get('url', ''),
                        'description': row.get('myValues', {}).get('QUICKDESCRIPTION', ''),
                    })
            if rows and rows[-1].get('docDate', '') < '2004-01-01':
                break
        else:
            _NDRC_OIL_CACHE = candidate_result
            return _NDRC_OIL_CACHE
        if candidate_result and not auth_failed:
            _NDRC_OIL_CACHE = candidate_result
            return _NDRC_OIL_CACHE
    _NDRC_OIL_CACHE = {}
    return _NDRC_OIL_CACHE


def check_window(window_date):
    date_text = f'{window_date.year}年{window_date.month}月{window_date.day}日'
    queries = [
        f'{date_text} 成品油 调价',
        f'{date_text} 国内成品油价格',
        f'{date_text} 成品油价格不作调整',
    ]
    official_rows = get_ndrc_oil_announcements().get(window_date.isoformat(), [])
    if official_rows:
        merged = merge_official_rows(official_rows)
        if merged['status'] != 'pending':
            return merged
    try:
        official_candidates = {}
        for query in queries:
            search_url = f'{NDRC_SEARCH_URL}?qt={quote(query)}'
            try:
                search_html = _fetch(search_url)
                official_candidates.update(_extract_ndrc_candidates(search_html))
            except requests.RequestException:
                continue
        candidates = official_candidates
        candidate_is_official = {link: True for link in candidates}
        if not candidates:
            candidates = {}
        for query in queries:
            try:
                search_url = f'{CCTV_SEARCH_URL}?qtext={quote(query)}&type=web'
                search_html = _fetch(search_url)
                cctv_candidates = _extract_cctv_candidates(search_html)
                candidates.update(cctv_candidates)
                candidate_is_official.update({link: False for link in cctv_candidates})
            except requests.RequestException:
                continue
        links = list(candidates)
    except requests.RequestException:
        return {
            'status': 'pending',
            'source': None,
            'announcement_url': None,
            'announcement_title': None,
            'effective_time': None,
            'gasoline_change': None,
            'diesel_change': None,
            'error': 'CCTV search unavailable',
        }

    for link in links:
        snippet = candidates[link]
        try:
            html = _fetch(link)
            soup = BeautifulSoup(html, 'html.parser')
            title = soup.title.get_text(' ', strip=True) if soup.title else ''
            body = soup.get_text(' ', strip=True)
        except requests.RequestException:
            title = snippet
            body = snippet
        combined_body = f'{body}\n{snippet}'
        text = f'{title}\n{combined_body}'
        exact_date = re.search(
            rf'{window_date.year}年\s*0?{window_date.month}月\s*0?{window_date.day}日'
            rf'|{window_date.year}-{window_date.month:02d}-{window_date.day:02d}',
            text,
        )
        if not exact_date:
            continue
        is_ndrc_source = (
            candidate_is_official.get(link, False)
            or '国家发改委' in text
            or '国家发展改革委' in text
        )
        is_temporary_control_title = (
            '国家对成品油价格实施调控' in title
            and '临时调控' in text
        )
        if '成品油' not in text:
            continue
        status = _parse_status(title, combined_body)
        if status == 'pending':
            continue
        prediction_words = ('预计', '或将', '可能', '概率', '预测')
        is_prediction = any(word in text for word in prediction_words)
        is_cctv_authoritative = (
            status != 'pending'
            and '国内成品油价格' in text
            and exact_date
            and not is_prediction
        )
        if not is_ndrc_source and not is_temporary_control_title and not is_cctv_authoritative:
            continue
        gasoline_change, diesel_change = _parse_standard_changes(text)
        if status == 'confirmed_temporary_control':
            gasoline_change, diesel_change = _parse_temporary_actual(text)
        if gasoline_change is None:
            gasoline_change = _parse_change(text, '汽油')
        if diesel_change is None:
            diesel_change = _parse_change(text, '柴油')
        return {
            'status': status,
            'source': (
                '国家发改委官方公告'
                if candidate_is_official.get(link, False)
                else (
                    '央视网，引用国家发改委消息'
                    if is_ndrc_source
                    else '央视网权威报道'
                )
            ),
            'announcement_url': link,
            'announcement_title': title,
            'effective_time': _parse_effective_time(title, combined_body),
            'gasoline_change': gasoline_change,
            'diesel_change': diesel_change,
            'error': None,
        }
    return {
        'status': 'pending',
        'source': None,
        'announcement_url': None,
        'announcement_title': None,
        'effective_time': None,
        'gasoline_change': None,
        'diesel_change': None,
        'error': None,
    }
