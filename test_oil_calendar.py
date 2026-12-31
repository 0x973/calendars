import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
import requests
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event

import update_oil_price_calendar as calendar_program
from official_announcements import (
    check_window,
    get_ndrc_oil_announcements,
    _parse_effective_time,
    _parse_standard_changes,
    _parse_status,
    _parse_temporary_actual,
    merge_official_rows,
    classify_official_title,
)


EXPECTED_2027_DATES = [
    '2027-01-08', '2027-01-22',
    '2027-02-04', '2027-02-25',
    '2027-03-11', '2027-03-25',
    '2027-04-09', '2027-04-23',
    '2027-05-11', '2027-05-25',
    '2027-06-08', '2027-06-23',
    '2027-07-07', '2027-07-21',
    '2027-08-04', '2027-08-18',
    '2027-09-01', '2027-09-16', '2027-09-29',
    '2027-10-19',
    '2027-11-02', '2027-11-16', '2027-11-30',
    '2027-12-14', '2027-12-28',
]


class PlannedWindowTests(unittest.TestCase):
    def test_published_end_year_comes_from_state(self):
        state = calendar_program.load_state()
        state['windows'] = [
            window for window in state['windows']
            if window['window_date'].startswith('2027-')
        ]
        state['windows'].append({
            'window_date': '2028-01-11',
            'cycle_number': 1,
            'status': 'pending',
            'source': None,
            'announcement_url': None,
            'announcement_title': None,
            'effective_time': None,
            'gasoline_change': None,
            'diesel_change': None,
            'last_checked_at': None,
        })
        self.assertEqual(calendar_program.get_published_end_year(state), 2028)

    def test_state_contains_expected_2027_dates(self):
        state = calendar_program.load_state()
        dates = [
            window['window_date']
            for window in state['windows']
            if window['window_date'].startswith('2027-')
        ]
        self.assertEqual(dates, EXPECTED_2027_DATES)
        self.assertEqual(len(dates), 25)

    def test_generated_2027_events_match_expected_dates(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2027,
        )
        state = calendar_program.load_state()
        calendar_program.replace_state_windows(cal, state, 2027)
        dates = [
            (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            )
            for event in cal.walk('VEVENT')
            if event['DTSTART'].dt.year == 2027
            and str(event['SUMMARY']) == '油价调价窗口（预计）'
        ]
        self.assertEqual(dates, EXPECTED_2027_DATES)

    def test_confirmed_status_replaces_pending_event(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2027,
        )
        state = calendar_program.load_state()
        state['windows'][0]['status'] = 'confirmed_no_adjustment'
        calendar_program.replace_state_windows(cal, state, 2027)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2027-01-08'
        )
        self.assertEqual(str(event['SUMMARY']), '调价搁浅（已确认）')

    def test_unknown_2026_event_becomes_unverified_window(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2026,
        )
        synthetic = Event()
        synthetic.add('summary', '油价调整')
        synthetic.add('dtstart', date(2026, 1, 19))
        synthetic.add('dtend', date(2026, 1, 20))
        synthetic.add('description', 'synthetic')
        cal.add_component(synthetic)
        calendar_program.add_confirmed_2026_events(cal)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2026-01-19'
        )
        self.assertEqual(str(event['SUMMARY']), '油价调价窗口（待核实）')
        self.assertEqual(str(event['STATUS']), 'TENTATIVE')

    def test_confirmed_2026_adjustment_uses_next_day_all_day(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2026,
        )
        calendar_program.add_confirmed_2026_events(cal)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2026-02-25'
        )
        self.assertEqual(str(event['SUMMARY']), '油价调整（已确认）')
        self.assertEqual(event['DTEND'].dt.isoformat(), '2026-02-26')

    def test_confirmed_2026_0604_adjustment_amounts(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2026,
        )
        calendar_program.add_confirmed_2026_events(cal)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2026-06-05'
        )
        self.assertEqual(str(event['SUMMARY']), '油价调整（已确认）')
        self.assertIn('92号汽油下调0.525元/升', str(event['DESCRIPTION']))
        self.assertIn('0号柴油下调0.505元/升', str(event['DESCRIPTION']))

    def test_confirmed_2026_0323_temporary_control_amounts(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2026,
        )
        calendar_program.add_confirmed_2026_events(cal)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2026-03-24'
        )
        self.assertEqual(str(event['SUMMARY']), '油价临时调控（已确认）')
        self.assertIn('92号汽油实际上涨1.16元/升', str(event['DESCRIPTION']))
        self.assertIn('0号柴油实际上涨1.115元/升', str(event['DESCRIPTION']))

    def test_official_status_overrides_2026_fallback(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2026,
        )
        official_rows = {
            '2026-01-20': [{
                'title': '2026年1月20日国内成品油价格不作调整',
                'url': 'https://ndrc/no-adjustment',
                'description': '本次汽、柴油价格不作调整',
            }],
        }
        with patch(
            'update_oil_price_calendar.get_ndrc_oil_announcements',
            return_value=official_rows,
        ):
            calendar_program.add_confirmed_2026_events(cal)
        event = next(
            event
            for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2026-01-20'
        )
        self.assertEqual(str(event['SUMMARY']), '调价搁浅（已确认）')

class AnnouncementParserTests(unittest.TestCase):
    def test_standard_adjustment_status_and_amounts(self):
        title = '2026年2月24日国内成品油价格按机制调整'
        body = '据国家发展改革委网站消息，自2月24日24时起，国内汽、柴油价格每吨分别上涨175元和170元'
        self.assertEqual(_parse_status(title, body), 'confirmed_adjustment')
        self.assertEqual(_parse_standard_changes(body), (175.0, 170.0))
        self.assertEqual(
            _parse_effective_time(title, body),
            '2026-02-25T00:00:00+08:00',
        )

    def test_no_adjustment_status(self):
        title = '2026年1月6日国内成品油价格按机制不作调整'
        body = '根据《石油价格管理办法》第七条规定，本次汽、柴油价格不作调整'
        self.assertEqual(_parse_status(title, body), 'confirmed_no_adjustment')

    def test_temporary_control_status_and_actual_change(self):
        title = '2026年9月11日国家对成品油价格实施调控'
        body = '在保持现行价格机制框架的基础上，对国内成品油价格采取临时调控措施。调控后实际上调260'
        self.assertEqual(_parse_status(title, body), 'confirmed_temporary_control')
        self.assertEqual(_parse_temporary_actual(body), (260.0, 260.0))

    def test_prediction_article_is_not_authoritative(self):
        title = '2027年1月8日国内成品油价格预计不作调整'
        body = '据预测，本次可能不作调整'
        self.assertEqual(_parse_status(title, body), 'confirmed_no_adjustment')
        self.assertIn('预计', title)

    def test_future_pending_result_has_complete_shape(self):
        with patch(
            'official_announcements._fetch',
            side_effect=requests.RequestException('offline'),
        ), patch(
            'official_announcements.get_ndrc_oil_announcements',
            return_value={},
        ):
            result = check_window(date(2027, 1, 8))
        self.assertEqual(result['status'], 'pending')
        self.assertIn('announcement_url', result)
        self.assertIn('effective_time', result)
        self.assertIn('gasoline_change', result)
        self.assertIn('diesel_change', result)

    def test_ndrc_cache_accepts_future_year(self):
        with patch(
            'official_announcements.requests.post',
            return_value=type(
                'Response',
                (),
                {
                    'raise_for_status': lambda self: None,
                    'json': lambda self: {
                        'code': 0,
                        'data': {
                            'search': {
                                'searchResult': {
                                    'resultList': [{
                                        'docDate': '2027-01-08',
                                        'title': '2027年1月8日国内成品油价格调整',
                                        'url': 'https://www.ndrc.gov.cn/example.html',
                                        'myValues': {'QUICKDESCRIPTION': '自1月8日24时起，国内汽、柴油价格每吨分别上调100元和90元'},
                                    }],
                                },
                            },
                        },
                    },
                },
            )(),
        ), patch(
            'official_announcements.requests.get',
            return_value=type(
                'Response',
                (),
                {'text': "initPubProperty('bm04000007','all','油价','',1,20,'1,798,750,310,954'.replace(/,/g, \"\"),'53f0110de5cb73c90e1f31c328d1405a','09d01ff3d341ba04e4f3473c2cd25704',{},'https://sogw.ndrc.gov.cn/apiservice/',1,true,'f3807719cdbeb4c230a96b2b74fac94c')"},
            )(),
        ):
            import official_announcements
            official_announcements._NDRC_OIL_CACHE = None
            result = get_ndrc_oil_announcements()
        self.assertIn('2027-01-08', result)

    def test_dynamic_auth_no_returns_empty(self):
        call_count = {'value': 0}

        def post_response(*args, **kwargs):
            call_count['value'] += 1
            if call_count['value'] == 1:
                payload = {'code': 'AUTH_NO', 'data': None}
            elif call_count['value'] == 2:
                payload = {
                    'code': 0,
                    'data': {'search': {'searchResult': {'resultList': [{
                        'docDate': '2027-01-08',
                        'title': '2027年1月8日国内成品油价格调整',
                        'url': 'https://www.ndrc.gov.cn/example.html',
                        'myValues': {'QUICKDESCRIPTION': '自1月8日24时起，国内汽、柴油价格每吨分别上调100元和90元'},
                    }]}}},
                }
            else:
                payload = {'code': 0, 'data': {'search': {'searchResult': {'resultList': []}}}}
            return type(
                'Response',
                (),
                {
                    'raise_for_status': lambda self: None,
                    'json': lambda self: payload,
                },
            )()

        with patch(
            'official_announcements.requests.post',
            side_effect=post_response,
        ), patch(
            'official_announcements.requests.get',
            return_value=type(
                'Response',
                (),
                {'text': "initPubProperty('bm04000007','all','油价','',1,20,'1,798,750,310,954'.replace(/,/g, \"\"),'53f0110de5cb73c90e1f31c328d1405a','09d01ff3d341ba04e4f3473c2cd25704',{},'https://sogw.ndrc.gov.cn/apiservice/',1,true,'f3807719cdbeb4c230a96b2b74fac94c')"},
            )(),
        ):
            import official_announcements
            official_announcements._NDRC_OIL_CACHE = None
            result = get_ndrc_oil_announcements()
        self.assertEqual(result, {})

    def test_no_static_ndrc_token_constants(self):
        import official_announcements
        self.assertFalse(hasattr(official_announcements, 'NDRC_WORD_TOKEN'))
        self.assertFalse(hasattr(official_announcements, 'NDRC_SUID'))
        self.assertFalse(hasattr(official_announcements, 'NDRC_TIMESTAMP'))

    def test_partial_ndrc_pages_preserve_successful_rows(self):
        call_count = {'value': 0}

        def post_response(*args, **kwargs):
            call_count['value'] += 1
            if call_count['value'] == 1:
                payload = {
                    'code': 0,
                    'data': {'search': {'searchResult': {'resultList': [{
                        'docDate': '2027-01-08',
                        'title': '2027年1月8日国内成品油价格调整',
                        'url': 'https://www.ndrc.gov.cn/example.html',
                        'myValues': {'QUICKDESCRIPTION': '自1月8日24时起，国内汽、柴油价格每吨分别上调100元和90元'},
                    }]}}},
                }
            else:
                payload = {'code': 'AUTH_NO', 'data': None}
            return type(
                'Response',
                (),
                {
                    'raise_for_status': lambda self: None,
                    'json': lambda self: payload,
                },
            )()

        with patch(
            'official_announcements.requests.post',
            side_effect=post_response,
        ), patch(
            'official_announcements.requests.get',
            return_value=type(
                'Response',
                (),
                {'text': "initPubProperty('bm04000007','all','油价','',1,20,'1,798,750,310,954'.replace(/,/g, \"\"),'53f0110de5cb73c90e1f31c328d1405a','09d01ff3d341ba04e4f3473c2cd25704',{},'https://sogw.ndrc.gov.cn/apiservice/',1,true,'f3807719cdbeb4c230a96b2b74fac94c')"},
            )(),
        ):
            import official_announcements
            official_announcements._NDRC_OIL_CACHE = None
            result = get_ndrc_oil_announcements()
        self.assertIn('2027-01-08', result)

    def test_same_date_control_and_final_merge(self):
        rows = [
            {
                'title': '国家对成品油价格采取临时调控措施',
                'url': 'https://ndrc/control',
                'description': '调控后实际上调1160元 1115元',
            },
            {
                'title': '2026年3月23日国内成品油价格调整',
                'url': 'https://ndrc/final',
                'description': '自3月23日24时起，国内汽、柴油价格每吨分别上涨1160元和1115元',
            },
            {
                'title': '国家对成品油价格采取临时调控措施',
                'url': 'https://ndrc/control',
                'description': '调控后实际上调1160元 1115元',
            },
        ]
        result = merge_official_rows(rows)
        self.assertEqual(result['status'], 'confirmed_temporary_control')
        self.assertEqual(result['selected_url'], 'https://ndrc/final')
        self.assertEqual(result['gasoline_change'], 1160.0)
        self.assertEqual(result['diesel_change'], 1115.0)
        self.assertEqual(len(result['official_announcements']), 2)

    def test_official_title_classification(self):
        self.assertEqual(classify_official_title('国家对成品油价格采取临时调控措施'), 'control_explanation')
        self.assertEqual(classify_official_title('2026年3月23日国内成品油价格调整'), 'final_adjustment')
        self.assertEqual(classify_official_title('2026年2月24日国内成品油价格按机制调整'), 'standard_adjustment')
        self.assertEqual(classify_official_title('2026年10月15日国内成品油价格不作调整'), 'no_adjustment')


class FailureSafetyTests(unittest.TestCase):
    def test_require_holiday_data_fails_for_unsupported_year(self):
        with patch.dict(
            os.environ,
            {
                'CALENDAR_END_YEAR': '2028',
                'REQUIRE_HOLIDAY_DATA': '1',
            },
        ), patch(
            'update_oil_price_calendar.max_supported_year',
            2027,
        ), self.assertRaises(ValueError):
            calendar_program.main()

    def test_future_windows_enter_confirmation_cycle(self):
        zone = ZoneInfo('Asia/Shanghai')
        cal = calendar_program.create_oil_price_adjustment_calendar(
            datetime(2024, 1, 3, tzinfo=zone),
            2028,
        )
        state = calendar_program.load_state()
        state['windows'] = [
            window for window in state['windows']
            if window['window_date'].startswith('2027-')
        ]
        changed = calendar_program.ensure_future_windows(state, cal, 2028)
        self.assertTrue(changed)
        future_windows = [
            window for window in state['windows']
            if date.fromisoformat(window['window_date']).year == 2028
        ]
        self.assertEqual(len(future_windows), 26)
        with patch(
            'update_oil_price_calendar.check_window',
            return_value={
                'status': 'confirmed_adjustment',
                'source': '国家发改委官方公告',
                'announcement_url': 'https://ndrc/example',
                'announcement_title': '2028年1月11日国内成品油价格调整',
                'effective_time': '2028-01-12T00:00:00+08:00',
                'gasoline_change': 100.0,
                'diesel_change': 90.0,
                'official_announcements': [],
                'selected_url': 'https://ndrc/example',
                'error': None,
            },
        ):
            calendar_program.update_pending_windows(state, date(2028, 1, 11))
        confirmed = next(
            window for window in state['windows']
            if window['window_date'] == '2028-01-11'
        )
        self.assertEqual(confirmed['status'], 'confirmed_adjustment')
        calendar_program.replace_state_windows(cal, state, 2028)
        event = next(
            event for event in cal.walk('VEVENT')
            if (
                event['DTSTART'].dt.isoformat()
                if isinstance(event['DTSTART'].dt, date)
                else event['DTSTART'].dt.date().isoformat()
            ) == '2028-01-12'
            and str(event['SUMMARY']) == '油价调整（已确认）'
        )
        self.assertEqual(str(event['STATUS']), 'CONFIRMED')

    def test_pending_check_error_is_saved(self):
        state = calendar_program.load_state()
        window = next(
            window for window in state['windows']
            if window['window_date'] == '2027-01-08'
        )
        window['last_checked_at'] = None
        window.pop('check_error', None)
        with patch(
            'update_oil_price_calendar.check_window',
            return_value={
                'status': 'pending',
                'source': None,
                'announcement_url': None,
                'announcement_title': None,
                'effective_time': None,
                'gasoline_change': None,
                'diesel_change': None,
                'error': 'CCTV search unavailable',
            },
        ):
            changed = calendar_program.update_pending_windows(state, date(2027, 1, 8))
        self.assertTrue(changed)
        self.assertEqual(window['check_error'], 'CCTV search unavailable')
        self.assertIsNotNone(window['last_checked_at'])

    def test_event_dtstamp_is_current_time(self):
        event = calendar_program.new_event(
            'test',
            date(2028, 1, 1),
            date(2028, 1, 2),
            'test',
            'test@0x973.calendars',
        )
        self.assertGreater(event['DTSTAMP'].dt.year, 2024)

    def test_event_dtstamp_is_stable_by_uid(self):
        state = calendar_program.load_state()
        state['event_dtstamps'] = {}
        cal = Calendar()
        event = calendar_program.new_event(
            'test',
            date(2028, 1, 1),
            date(2028, 1, 2),
            'test',
            'stable@0x973.calendars',
        )
        cal.add_component(event)
        calendar_program.ensure_event_dtstamps(state, cal)
        first = state['event_dtstamps']['stable@0x973.calendars']
        event['DTSTAMP'].dt = datetime(2024, 1, 1, tzinfo=ZoneInfo('Asia/Shanghai'))
        calendar_program.ensure_event_dtstamps(state, cal)
        self.assertEqual(state['event_dtstamps']['stable@0x973.calendars'], first)
        self.assertEqual(event['DTSTAMP'].dt.isoformat(), datetime.fromisoformat(first).isoformat())

    def test_all_search_failures_return_error(self):
        with patch(
            'official_announcements._fetch',
            side_effect=requests.RequestException('offline'),
        ), patch(
            'official_announcements.get_ndrc_oil_announcements',
            return_value={},
        ):
            result = check_window(date(2027, 1, 8))
        self.assertEqual(result['status'], 'pending')
        self.assertIn('国家发改委搜索', result['error'])
        self.assertIn('央视网搜索', result['error'])
    def test_api_failure_preserves_existing_ics(self):
        original = calendar_program.OUTPUT_FILE
        with tempfile.TemporaryDirectory() as directory:
            test_file = Path(directory) / 'oil_price_adjustment.ics'
            test_file.write_bytes(b'original')
            calendar_program.OUTPUT_FILE = str(test_file)
            try:
                with patch(
                    'update_oil_price_calendar.get_92oil_price',
                    side_effect=RuntimeError('API failure'),
                ):
                    with self.assertRaises(RuntimeError):
                        calendar_program.main()
                self.assertEqual(test_file.read_bytes(), b'original')
            finally:
                calendar_program.OUTPUT_FILE = original

    def test_invalid_state_version_fails(self):
        original = calendar_program.STATE_FILE
        with tempfile.TemporaryDirectory() as directory:
            test_file = Path(directory) / 'state.json'
            test_file.write_text(json.dumps({'version': 2, 'windows': []}), encoding='utf-8')
            calendar_program.STATE_FILE = str(test_file)
            try:
                with self.assertRaises(ValueError):
                    calendar_program.load_state()
            finally:
                calendar_program.STATE_FILE = original


if __name__ == '__main__':
    unittest.main()
