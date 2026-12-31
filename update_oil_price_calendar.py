import os
import json
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event
from chinese_calendar import is_workday
from chinese_calendar.constants import holidays
import requests
from official_announcements import (
    check_window,
    get_ndrc_oil_announcements,
    _parse_official_description,
)

min_supported_year = min(holidays.keys()).year
max_supported_year = max(holidays.keys()).year
TIME_ZONE = ZoneInfo('Asia/Shanghai')
OUTPUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'oil_price_adjustment.ics')
API_URL = 'https://v2.xxapi.cn/api/oilPrice'
SINOPEC_SOURCE_URL = 'https://cx.sinopecsales.com/yjkqiantai/'
SINOPEC_PAGE_URL = 'https://cx.sinopecsales.com/yjkqiantai/core/main'
SINOPEC_DATA_URL = 'https://cx.sinopecsales.com/yjkqiantai/data'
API_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
}
REGIONS = ['天津市', '河北省', '江苏省', '浙江省']
SINOPEC_PROVINCES = {
    '天津市': '12',
    '河北省': '13',
    '江苏省': '32',
    '浙江省': '33',
}
DEFAULT_END_YEAR = 2030
CALENDAR_START_DATE = date(2026, 1, 1)
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'oil_price_adjustment_state.json')

os.environ['TZ'] = 'Asia/Shanghai'
time.tzset()


def is_supported_workday(current_date):
    if min_supported_year <= current_date.year <= max_supported_year:
        return is_workday(current_date)
    return current_date.weekday() < 5


def get_92oil_price(region_names):
    for attempt in range(2):
        try:
            response = requests.get(API_URL, headers=API_HEADERS, timeout=6.0)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError('API response is not an object')
            if payload.get('code') != 200:
                raise ValueError(f"API error code: {payload.get('code')}")
            data = payload.get('data', [])
            if not isinstance(data, list):
                raise ValueError('API data is not a list')

            result = {}
            for region in region_names:
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    if item.get('regionName') == region:
                        result[region] = {
                            'price': item.get('n92'),
                            'priceChange': item.get('n92Change'),
                            'date': item.get('date'),
                            'source': '第三方油价接口',
                            'source_url': API_URL,
                        }
                        break
            missing_regions = [region for region in region_names if region not in result]
            if missing_regions:
                raise ValueError(f"API missing regions: {', '.join(missing_regions)}")
            invalid_regions = [
                region
                for region, data in result.items()
                if not isinstance(data['price'], (int, float))
                or isinstance(data['price'], bool)
                or not isinstance(data['priceChange'], (int, float))
                or isinstance(data['priceChange'], bool)
            ]
            if invalid_regions:
                raise ValueError(f"API invalid price fields: {', '.join(invalid_regions)}")
            dates = {data['date'] for data in result.values()}
            if len(dates) != 1:
                raise ValueError('API regions have inconsistent data dates')
            try:
                date.fromisoformat(next(iter(dates)))
            except (TypeError, ValueError) as error:
                raise ValueError('API data date is invalid') from error
            return result
        except (requests.RequestException, ValueError, KeyError) as error:
            if attempt == 1:
                try:
                    return get_sinopec_92oil_price(region_names)
                except (requests.RequestException, ValueError, KeyError) as fallback_error:
                    raise RuntimeError(
                        f"油价 API 请求失败: {error}; 中石化官方备用请求失败: {fallback_error}"
                    ) from fallback_error
            time.sleep(1)


def get_sinopec_92oil_price(region_names):
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0',
        'Accept': 'application/json,text/plain,*/*',
        'Referer': SINOPEC_PAGE_URL,
    })
    result = {}
    for region in region_names:
        province_id = SINOPEC_PROVINCES.get(region)
        if province_id is None:
            raise ValueError(f"Unknown Sinopec province: {region}")
        session.cookies.clear()
        switch_response = session.post(
            f'{SINOPEC_DATA_URL}/switchProvince',
            json={'provinceId': province_id},
            timeout=8,
        )
        switch_response.raise_for_status()
        response = session.get(f'{SINOPEC_DATA_URL}/initMainData', timeout=8)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError('Sinopec response is not an object')
        data = payload.get('data', {})
        province_data = data.get('provinceData')
        province_check = data.get('provinceCheck', {})
        if not isinstance(province_data, dict):
            raise ValueError(f"Sinopec missing province data: {region}")
        expected_province = {
            '天津市': '天津',
            '河北省': '河北',
            '江苏省': '江苏',
            '浙江省': '浙江',
        }[region]
        if province_check.get('PROVINCE_NAME') != expected_province:
            raise ValueError(f"Sinopec province mismatch: {region}")
        price = province_data.get('GAS_92')
        change = province_data.get('GAS_92_STATUS')
        start_date = province_data.get('START_DATE')
        if not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
            raise ValueError(f"Sinopec invalid 92 price: {region}")
        if not isinstance(change, (int, float)) or isinstance(change, bool):
            raise ValueError(f"Sinopec invalid 92 change: {region}")
        if not isinstance(start_date, str):
            raise ValueError(f"Sinopec missing start date: {region}")
        try:
            effective_date = datetime.strptime(start_date, '%Y-%m-%d %H:%M:%S').date() + timedelta(days=1)
        except ValueError as error:
            raise ValueError(f"Sinopec invalid start date: {region}") from error
        result[region] = {
            'price': price,
            'priceChange': change,
            'date': effective_date.isoformat(),
            'source': '中石化官方油价页面',
            'source_url': SINOPEC_SOURCE_URL,
        }
    return result

def add_workdays(start_date, workdays):
    current_date = start_date
    days_added = 0
    while days_added < workdays:
        current_date += timedelta(days=1)
        
        if is_supported_workday(current_date):
            days_added += 1
                
    return current_date

def new_event(
    summary,
    dtstart,
    dtend,
    description,
    uid,
    sequence=0,
    last_modified=None,
    url=None,
):
    event = Event()
    event.add('uid', uid)
    event.add('dtstamp', datetime(2024, 1, 1, tzinfo=TIME_ZONE))
    event.add('sequence', sequence)
    if last_modified:
        event.add('last-modified', last_modified)
    if url:
        event.add('url', url)
    event.add('summary', summary)
    event.add('dtstart', dtstart)
    event.add('dtend', dtend)
    event.add('description', description)
    event.add(
        'status',
        'TENTATIVE' if ('预计' in summary or '待核实' in summary) else 'CONFIRMED',
    )
    event.add('transp', 'TRANSPARENT')
    event.add('categories', '油价')
    return event


def format_liter_change(value):
    liters = value / 1000
    if liters > 0:
        return f"上涨{liters:g}元/升"
    if liters < 0:
        return f"下调{-liters:g}元/升"
    return "不变"


def format_oil_change(gasoline_change, diesel_change):
    lines = []
    if gasoline_change is not None:
        lines.append(f"92号汽油{format_liter_change(gasoline_change)}")
    if diesel_change is not None:
        lines.append(f"0号柴油{format_liter_change(diesel_change)}")
    return lines


def create_oil_price_adjustment_calendar(first_adjustment_date, year):
    cal = Calendar()
    cal.add('prodid', '-//0x973//China Oil Price Calendar//ZH')
    cal.add('version', '2.0')
    cal.add('method', 'PUBLISH')
    cal.add('calscale', 'GREGORIAN')
    cal.add('x-wr-calname', '中国油价日历')
    cal.add('x-wr-timezone', 'Asia/Shanghai')
    cal.add('x-published-ttl', 'PT1H')

    current_date = first_adjustment_date
    adjustment_count = 0
    current_year = current_date.year

    while current_date.year <= year:
        if current_date.year != current_year:
            current_year = current_date.year
            adjustment_count = 0
            
        if is_supported_workday(current_date):
            adjustment_count += 1
            description = f'这是今年第{adjustment_count}次油价调整'
            dtstart = current_date.replace(hour=23, minute=59, second=59)
            dtend = (current_date + timedelta(days=1)).replace(hour=0, minute=0, second=0)
            event = new_event(
                '油价调整',
                dtstart,
                dtend,
                description,
                uid=f'oil-adjustment-{current_date:%Y%m%d}@0x973.calendars',
            )
            cal.add_component(event)

            current_date = add_workdays(current_date, 10)
        else:
            current_date += timedelta(days=1)

    return cal

def add_today_oil_price_event(cal, datas, regions, sequence=0):
    today = datetime.now(TIME_ZONE).date()
    dtstart = today
    dtend = dtstart + timedelta(days=1)
    data_dates = {
        datas[region].get('date')
        for region in regions
        if datas.get(region)
    }
    if len(data_dates) != 1:
        raise ValueError('Oil price regions have inconsistent data dates')
    data_date = date.fromisoformat(next(iter(data_dates)))
    if data_date > today:
        raise ValueError('Oil price data date is in the future')
    if data_date == today:
        summary = '今日油价'
    else:
        summary = f'最新油价（数据日期 {data_date.isoformat()}）'
    lines = []
    for region in regions:
        data = datas.get(region)
        if data is None or data.get('price') is None or data.get('priceChange') is None:
            lines.append(f"{region}92号汽油数据缺失")
        else:
            lines.append(
                f"{region}92号汽油{data['price']}元/升，"
                f"较上次调整{data['priceChange']}元/升"
            )
    lines.append(f"数据日期：{data_date.isoformat()}")
    lines.append(f"数据来源：{datas[regions[0]].get('source', '未知')}")
    description = "\n".join(lines)
    event = new_event(
        summary,
        dtstart,
        dtend,
        description,
        uid=f'oil-price-{today:%Y%m%d}@0x973.calendars',
        sequence=sequence,
        last_modified=datetime.combine(data_date, datetime.min.time(), tzinfo=TIME_ZONE),
        url=datas[regions[0]].get('source_url'),
    )
    cal.add_component(event)


def remove_events_before(cal, cutoff_date):
    for event in list(cal.walk('VEVENT')):
        dtstart = event['DTSTART'].dt
        event_date = dtstart.date() if isinstance(dtstart, datetime) else dtstart
        if event_date < cutoff_date:
            cal.subcomponents.remove(event)


def load_state():
    with open(STATE_FILE, encoding='utf-8') as state_file:
        state = json.load(state_file)
    if state.get('version') != 1:
        raise ValueError('Unsupported state file version')
    if not isinstance(state.get('windows'), list):
        raise ValueError('State windows must be a list')
    if not isinstance(state.setdefault('oil_price_revisions', {}), dict):
        raise ValueError('State oil_price_revisions must be an object')
    required = {
        'window_date', 'cycle_number', 'status', 'source',
        'announcement_url', 'announcement_title', 'effective_time',
        'gasoline_change', 'diesel_change', 'last_checked_at',
    }
    allowed_statuses = {
        'pending', 'confirmed_adjustment',
        'confirmed_no_adjustment', 'confirmed_temporary_control',
    }
    seen_dates = set()
    for window in state['windows']:
        if not isinstance(window, dict) or not required.issubset(window):
            raise ValueError('State window is missing required fields')
        if window['status'] not in allowed_statuses:
            raise ValueError(f"Unsupported state status: {window['status']}")
        window_date = date.fromisoformat(window['window_date'])
        if window_date in seen_dates:
            raise ValueError(f"Duplicate state window: {window_date}")
        seen_dates.add(window_date)
        if not isinstance(window['cycle_number'], int):
            raise ValueError('State cycle_number must be an integer')
        if 'official_announcements' in window and not isinstance(window['official_announcements'], list):
            raise ValueError('State official_announcements must be a list')
        if 'selected_url' in window and window['selected_url'] is not None and not isinstance(window['selected_url'], str):
            raise ValueError('State selected_url must be a string or null')
    return state


def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as state_file:
        json.dump(state, state_file, ensure_ascii=False, indent=2)
        state_file.write('\n')


def get_oil_price_revision(state, uid, fingerprint):
    revisions = state['oil_price_revisions']
    current = revisions.get(uid)
    if current is None:
        revisions[uid] = {'revision': 0, 'fingerprint': fingerprint}
        return 0, True
    if current.get('fingerprint') != fingerprint:
        current['revision'] = current.get('revision', 0) + 1
        current['fingerprint'] = fingerprint
        return current.get('revision', 0), True
    return current.get('revision', 0), False


def update_pending_windows(state, today):
    changed = False
    for window in state['windows']:
        window_date = date.fromisoformat(window['window_date'])
        if window['status'] != 'pending' or window_date > today:
            continue
        result = check_window(window_date)
        checked_at = datetime.now(TIME_ZONE).isoformat()
        if result['status'] == 'pending':
            window['last_checked_at'] = checked_at
            window.pop('check_error', None)
            continue
        window['last_checked_at'] = checked_at
        window.pop('check_error', None)
        changed = True
        if result['status'] != 'pending':
            window.update({
                'status': result['status'],
                'source': result['source'],
                'announcement_url': result['announcement_url'],
                'announcement_title': result['announcement_title'],
                'effective_time': result['effective_time'],
                'gasoline_change': result['gasoline_change'],
                'diesel_change': result['diesel_change'],
                'official_announcements': result.get('official_announcements', []),
                'selected_url': result.get('selected_url'),
            })
            changed = True
    return changed


def add_planned_window_event(cal, window_date, cycle_number, window):
    status = window['status']
    dtstart = window_date
    dtend = window_date + timedelta(days=1)
    sequence = 0
    last_modified = None
    if status == 'pending':
        summary = '油价调价窗口（预计）'
        description = f'2027年第{cycle_number}个计划窗口；待官方确认'
    elif status == 'confirmed_no_adjustment':
        summary = '调价搁浅（已确认）'
        description = f'2027年第{cycle_number}个窗口；官方确认不作调整'
        sequence = 1
        last_modified = (
            datetime.fromisoformat(window['last_checked_at'])
            if window.get('last_checked_at')
            else None
        )
    elif status == 'confirmed_temporary_control':
        summary = '油价临时调控（已确认）'
        description = f'2027年第{cycle_number}个窗口；官方确认临时调控'
        sequence = 1
        last_modified = (
            datetime.fromisoformat(window['last_checked_at'])
            if window.get('last_checked_at')
            else None
        )
    else:
        summary = '油价调整（已确认）'
        description = f'2027年第{cycle_number}个窗口；官方确认实际调整'
        sequence = 1
        last_modified = (
            datetime.fromisoformat(window['last_checked_at'])
            if window.get('last_checked_at')
            else None
        )
        if window.get('effective_time'):
            effective = datetime.fromisoformat(window['effective_time'])
            dtstart = effective.date()
            dtend = dtstart + timedelta(days=1)
        if window.get('gasoline_change') is not None:
            description += f'\n92号汽油{format_liter_change(window["gasoline_change"])}'
        if window.get('diesel_change') is not None:
            description += f'\n0号柴油{format_liter_change(window["diesel_change"])}'
    uid = f'oil-window-{window_date:%Y%m%d}@0x973.calendars'
    cal.add_component(new_event(
        summary,
        dtstart,
        dtend,
        description,
        uid=uid,
        sequence=sequence,
        last_modified=last_modified,
        url=window.get('selected_url') or window.get('announcement_url'),
    ))


def replace_2027_events(cal, state):
    for event in list(cal.walk('VEVENT')):
        dtstart = event['DTSTART'].dt
        event_date = dtstart.date() if isinstance(dtstart, datetime) else dtstart
        if event_date.year == 2027 and str(event.get('SUMMARY')) == '油价调整':
            cal.subcomponents.remove(event)
    for window in state['windows']:
        add_planned_window_event(
            cal,
            date.fromisoformat(window['window_date']),
            window['cycle_number'],
            window,
        )


def add_confirmed_2026_events(cal):
    confirmed = {
        date(2026, 1, 6): 'confirmed_no_adjustment',
        date(2026, 1, 20): 'confirmed_adjustment',
        date(2026, 2, 3): 'confirmed_adjustment',
        date(2026, 2, 24): 'confirmed_adjustment',
        date(2026, 3, 9): 'confirmed_adjustment',
        date(2026, 3, 23): 'confirmed_temporary_control',
        date(2026, 4, 7): 'confirmed_temporary_control',
        date(2026, 4, 21): 'confirmed_adjustment',
        date(2026, 5, 21): 'confirmed_adjustment',
        date(2026, 5, 8): 'confirmed_adjustment',
        date(2026, 6, 4): 'confirmed_adjustment',
        date(2026, 6, 18): 'confirmed_adjustment',
        date(2026, 7, 3): 'confirmed_adjustment',
        date(2026, 7, 17): 'confirmed_adjustment',
        date(2026, 7, 31): 'confirmed_adjustment',
        date(2026, 8, 14): 'confirmed_adjustment',
        date(2026, 8, 28): 'confirmed_adjustment',
        date(2026, 9, 11): 'confirmed_temporary_control',
        date(2026, 9, 24): 'confirmed_temporary_control',
        date(2026, 10, 15): 'confirmed_no_adjustment',
        date(2026, 10, 29): 'confirmed_temporary_control',
        date(2026, 11, 12): 'confirmed_adjustment',
        date(2026, 11, 26): 'confirmed_adjustment',
        date(2026, 12, 10): 'confirmed_no_adjustment',
        date(2026, 12, 24): 'confirmed_adjustment',
    }
    amounts = {
        date(2026, 1, 20): (85.0, 85.0),
        date(2026, 2, 3): (205.0, 195.0),
        date(2026, 2, 24): (175.0, 170.0),
        date(2026, 3, 9): (695.0, 670.0),
        date(2026, 3, 23): (1160.0, 1115.0),
        date(2026, 4, 7): (420.0, 400.0),
        date(2026, 4, 21): (-555.0, -530.0),
        date(2026, 5, 8): (320.0, 310.0),
        date(2026, 6, 4): (-525.0, -505.0),
        date(2026, 6, 18): (-515.0, -495.0),
        date(2026, 7, 3): (-950.0, -915.0),
        date(2026, 7, 17): (300.0, 290.0),
        date(2026, 8, 14): (-230.0, -220.0),
        date(2026, 9, 11): (260.0, 260.0),
        date(2026, 9, 24): (395.0, 385.0),
        date(2026, 10, 29): (345.0, 335.0),
        date(2026, 11, 12): (-645.0, -625.0),
        date(2026, 12, 24): (-275.0, -270.0),
    }
    official_announcements = get_ndrc_oil_announcements()
    for event in list(cal.walk('VEVENT')):
        dtstart = event['DTSTART'].dt
        event_date = dtstart.date() if isinstance(dtstart, datetime) else dtstart
        if event_date.year != 2026 or str(event.get('SUMMARY')) != '油价调整':
            continue
        status = confirmed.get(event_date, 'pending')
        official_rows = official_announcements.get(event_date.isoformat(), [])
        from official_announcements import merge_official_rows
        merged = merge_official_rows(official_rows)
        official_amounts = (merged['gasoline_change'], merged['diesel_change'])
        if official_amounts[0] is not None:
            amounts[event_date] = official_amounts
        cal.subcomponents.remove(event)
        event_dtstart = event_date
        event_dtend = event_date + timedelta(days=1)
        if status == 'pending':
            summary = '油价调价窗口（待核实）'
            description = '该窗口官方公告待核实'
            sequence = 0
        elif status == 'confirmed_no_adjustment':
            summary = '调价搁浅（已确认）'
            description = '官方确认：本次不作调整'
            sequence = 1
        elif status == 'confirmed_temporary_control':
            summary = '油价临时调控（已确认）'
            description = '官方确认临时调控'
            sequence = 1
            event_dtstart = event_date + timedelta(days=1)
            event_dtend = event_dtstart + timedelta(days=1)
            gasoline, diesel = amounts.get(event_date, (None, None))
            if gasoline is not None:
                description += f'\n92号汽油实际{format_liter_change(gasoline)}'
            if diesel is not None:
                description += f'\n0号柴油实际{format_liter_change(diesel)}'
        else:
            summary = '油价调整（已确认）'
            description = '官方确认实际调整'
            sequence = 1
            event_dtstart = event_date + timedelta(days=1)
            event_dtend = event_dtstart + timedelta(days=1)
            gasoline, diesel = amounts.get(event_date, (None, None))
            if gasoline is not None:
                description += f'\n92号汽油{format_liter_change(gasoline)}'
            if diesel is not None:
                description += f'\n0号柴油{format_liter_change(diesel)}'
        cal.add_component(new_event(
            summary,
            event_dtstart,
            event_dtend,
            description,
            uid=f'oil-adjustment-{event_date:%Y%m%d}@0x973.calendars',
            sequence=sequence,
            last_modified=datetime(2026, event_date.month, event_date.day, tzinfo=TIME_ZONE),
            url=merged['selected_url'],
        ))


def replace_future_events_with_planned_windows(cal):
    for event in list(cal.walk('VEVENT')):
        dtstart = event['DTSTART'].dt
        event_date = dtstart.date() if isinstance(dtstart, datetime) else dtstart
        if event_date.year > 2027 and str(event.get('SUMMARY')) == '油价调整':
            cal.subcomponents.remove(event)
            dtstart = datetime.combine(event_date, datetime.min.time(), tzinfo=TIME_ZONE).replace(hour=23, minute=59, second=59)
            dtend = datetime.combine(event_date + timedelta(days=1), datetime.min.time(), tzinfo=TIME_ZONE)
            cal.add_component(new_event(
                '油价调价窗口（预计）',
                event_date,
                event_date + timedelta(days=1),
                f'{event_date.year}年预计窗口；待官方确认',
                uid=f'oil-window-{event_date:%Y%m%d}@0x973.calendars',
            ))


def main():
    current_year = datetime.now(TIME_ZONE).year
    end_year = int(os.environ.get('CALENDAR_END_YEAR', DEFAULT_END_YEAR))
    if end_year < 2026:
        raise ValueError('CALENDAR_END_YEAR cannot be before 2026')
    year = max(current_year, end_year)
    first_adjustment_date = datetime(2024, 1, 3, tzinfo=TIME_ZONE)
    cal = create_oil_price_adjustment_calendar(first_adjustment_date, year)
    remove_events_before(cal, CALENDAR_START_DATE)
    state = load_state()
    today = datetime.now(TIME_ZONE).date()
    if update_pending_windows(state, today):
        save_state(state)
    replace_2027_events(cal, state)
    add_confirmed_2026_events(cal)
    replace_future_events_with_planned_windows(cal)

    datas = get_92oil_price(REGIONS)
    if datas:
        today = datetime.now(TIME_ZONE).date()
        data_date = date.fromisoformat(datas[REGIONS[0]]['date'])
        fingerprint = json.dumps(datas, ensure_ascii=False, sort_keys=True)
        uid = f'oil-price-{today:%Y%m%d}@0x973.calendars'
        revision, revision_changed = get_oil_price_revision(state, uid, fingerprint)
        if revision_changed:
            save_state(state)
        add_today_oil_price_event(cal, datas, REGIONS, sequence=revision)

    if year > max_supported_year:
        print(
            f"提示：{max_supported_year + 1} 年及以后尚未有中国法定节假日和调休数据，"
            "程序按周一至周五为工作日生成。"
        )

    with open(OUTPUT_FILE, 'wb') as calendar_file:
        calendar_file.write(cal.to_ical())

    print(f"iCalendar file '{OUTPUT_FILE}' created successfully!")


if __name__ == '__main__':
    main()
