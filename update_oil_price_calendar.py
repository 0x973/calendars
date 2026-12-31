import os
import json
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event
from chinese_calendar import is_workday
from chinese_calendar.constants import holidays
import requests
from official_announcements import check_window

min_supported_year = min(holidays.keys()).year
max_supported_year = max(holidays.keys()).year
TIME_ZONE = ZoneInfo('Asia/Shanghai')
OUTPUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'oil_price_adjustment.ics')
API_URL = 'https://v2.xxapi.cn/api/oilPrice'
API_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
}
REGIONS = ['天津市', '河北省', '江苏省', '浙江省']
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
            return result
        except (requests.RequestException, ValueError, KeyError) as error:
            if attempt == 1:
                raise RuntimeError(f"油价 API 请求失败: {error}") from error
            time.sleep(1)

def add_workdays(start_date, workdays):
    current_date = start_date
    days_added = 0
    while days_added < workdays:
        current_date += timedelta(days=1)
        
        if is_supported_workday(current_date):
            days_added += 1
                
    return current_date

def new_event(summary, dtstart, dtend, description):
    event = Event()
    event.add('summary', summary)
    event.add('dtstart', dtstart)
    event.add('dtend', dtend)
    event.add('description', description)
    return event

def create_oil_price_adjustment_calendar(first_adjustment_date, year):
    cal = Calendar()
    cal.add('prodid', '-//Oil Price Adjustment Calendar//example.com//')
    cal.add('version', '2.0')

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
            event = new_event('油价调整', dtstart, dtend, description)
            cal.add_component(event)

            current_date = add_workdays(current_date, 10)
        else:
            current_date += timedelta(days=1)

    return cal

def add_today_oil_price_event(cal, datas, regions):
    dtstart = datetime.now(TIME_ZONE).date()
    dtend = dtstart + timedelta(days=1)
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
    description = "\n".join(lines)
    event = new_event('今日油价', dtstart, dtend, description)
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
    return state


def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as state_file:
        json.dump(state, state_file, ensure_ascii=False, indent=2)
        state_file.write('\n')


def update_pending_windows(state, today):
    changed = False
    for window in state['windows']:
        window_date = date.fromisoformat(window['window_date'])
        if window['status'] != 'pending' or window_date > today:
            continue
        result = check_window(window_date)
        checked_at = datetime.now(TIME_ZONE).isoformat()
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
            })
            changed = True
    return changed


def add_planned_window_event(cal, window_date, cycle_number, window):
    status = window['status']
    dtstart = datetime.combine(window_date, datetime.min.time(), tzinfo=TIME_ZONE).replace(hour=23, minute=59, second=59)
    dtend = datetime.combine(window_date + timedelta(days=1), datetime.min.time(), tzinfo=TIME_ZONE)
    if status == 'pending':
        summary = '油价调价窗口（预计）'
        description = f'2027年第{cycle_number}个计划调价窗口，等待国家发改委公告确认'
    elif status == 'confirmed_no_adjustment':
        summary = '调价搁浅（已确认）'
        description = f'2027年第{cycle_number}个调价窗口，国家发改委确认不作调整'
    elif status == 'confirmed_temporary_control':
        summary = '油价临时调控（已确认）'
        description = f'2027年第{cycle_number}个调价窗口，国家发改委确认临时调控'
    else:
        summary = '油价调整（已确认）'
        description = f'2027年第{cycle_number}个调价窗口，国家发改委确认实际调整'
        if window.get('effective_time'):
            dtstart = datetime.fromisoformat(window['effective_time'])
            dtend = dtstart + timedelta(seconds=1)
        if window.get('gasoline_change') is not None:
            description += f'\n汽油变化{window["gasoline_change"]}元/吨'
        if window.get('diesel_change') is not None:
            description += f'\n柴油变化{window["diesel_change"]}元/吨'
    if window.get('source'):
        description += f'\n来源：{window["source"]}'
    if window.get('announcement_url'):
        description += f'\n公告：{window["announcement_url"]}'
    cal.add_component(new_event(summary, dtstart, dtend, description))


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
                dtstart,
                dtend,
                f'{event_date.year}年预计调价窗口，等待国家发改委公告确认',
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
    replace_future_events_with_planned_windows(cal)

    datas = get_92oil_price(REGIONS)
    if datas:
        add_today_oil_price_event(cal, datas, REGIONS)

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
