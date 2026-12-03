"""Schedule changes for purchasing: shipped, date changes, new lines, region moves."""
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('APP_DATA_DIR', tempfile.mkdtemp(prefix='prod-schedule-tests-'))
os.environ.setdefault('SECRET_KEY', 'test-secret-key')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl
import app
from db import db_conn
from werkzeug.security import generate_password_hash

H = ['Order Number', 'Daemco Purchase Order', 'Supplier', 'Item Code', 'Item Description', 'Quantity',
     'Estimated Completion Date', 'Must Ship Date', 'unit price']
F = ['Order Number', 'Daemco Purchase Order', 'Item Code', 'Item Description', 'Quantity',
     'Estimated Completion Date', 'Foundry']

BEFORE = {
    'MELBOURNE': [H,
        ['DPL1', 'PO-1', 'JS', 'RSV0100', 'DN100 Gate Valve', '10', '2026/10/1', '2026-10-20', '99'],     # fully shipped
        ['DPL2', 'PO-2', 'JS', 'ES0300', 'Extension Spindle 300', '50', '2026/10/10', '', '5'],           # partly: 50 -> 20
        ['DPL3', 'PO-3', 'JC', 'ACSVL', 'VIC Sluice Valve Frame and lid', '30', '2026/10/14 ready to ship', '', '1'],
        ['DPL3', 'PO-3', 'JC', 'ACSVL', 'VIC Sluice Valve Frame and lid', '6', '2026/10/14 ready to ship', '', '1'],
        ['DPL4', 'PO-4', 'XM', 'GASK0080TD', 'DN80 EPDM GASKET', '1000', '2026/10/20', '2026-11-01', '1'],  # earlier
        ['DPL5', 'PO-5', 'XM', 'UMC0100', 'DN100 Coupling', '12', '2026/10/30', '', '1'],                  # remark only
        ['DPL6', 'PO-6', 'XM', 'DFC30PF', 'DN300 Connector', '36', '2026/10/12', '', '1'],                 # moves to FIJI
    ],
    'DI FITTING': [F, ['DPL7', 'PO-7', 'DFT1008F', 'DN100 Tee', '20', '2026/10/09', 'RB']]}            # unchanged

AFTER = {
    'MELBOURNE': [H,
        ['DPL2', 'PO-2', 'JS', 'ES0300', 'Extension Spindle 300', '20', '2026/10/10', '', '5'],
        ['DPL3', 'PO-3', 'JC', 'ACSVL', 'VIC Sluice Valve Frame and lid', '36', '2026/10/20 ready to ship', '', '1'],
        ['DPL4', 'PO-4', 'XM', 'GASK0080TD', 'DN80 EPDM GASKET', '1000', '2026/10/17', '2026-11-05', '1'],
        ['DPL5', 'PO-5', 'XM', 'UMC0100', 'DN100 Coupling', '12', '2026/10/30 waiting for casting', '', '1'],
        ['DPL8', 'PO-8', 'LX', 'APSSSR0150', 'SS316 STRAP DN150', '150', '2026/11/15', '', '1'],            # new
    ],
    'FIJI': [H, ['DPL6', 'PO-6', 'XM', 'DFC30PF', 'DN300 Connector', '36', '2026/10/12', '', '1']],
    'DI FITTING': [F, ['DPL7', 'PO-7', 'DFT1008F', 'DN100 Tee', '20', '2026/10/09', 'RB']]}


class PurchasingExportTests(unittest.TestCase):
    def setUp(self):
        app.app.config.update(TESTING=True)
        shutil.rmtree(app.HISTORY_DIR, ignore_errors=True)
        os.makedirs(os.path.join(app.HISTORY_DIR, '20261001-080000-000000'))
        first = os.path.join(app.HISTORY_DIR, '20261001-080000-000000')
        app.save_json(os.path.join(first, 'meta.json'), {'filename': 'Production Schedule 01.10.xlsx', 'applied_at': '2026-10-01 08:00'})
        second = os.path.join(app.HISTORY_DIR, '20261008-080000-000000')
        os.makedirs(second)
        app.save_json(os.path.join(second, 'replaced_schedule.json'), BEFORE)
        app.save_json(os.path.join(second, 'meta.json'), {'filename': 'Production Schedule 08.10.xlsx', 'applied_at': '2026-10-08 08:00'})
        app.save_json(app.CURRENT_FILE, AFTER)
        app.save_json(app.INSPECTIONS_CACHE, {'MELBOURNE|PO-2|ES0300': [{'result': 'Pass'}]})
        with db_conn() as conn:
            conn.execute('DELETE FROM users')
            conn.execute('DELETE FROM outstanding_jobs')
            for name, role in (('boss', 'admin'), ('hq1', 'hq'), ('yu', 'inspector')):
                conn.execute('INSERT INTO users (username,password_hash,role) VALUES (?,?,?)',
                             (name, generate_password_hash('x' * 12), role))
            self.ids = {r['username']: r['id'] for r in conn.execute('SELECT id, username FROM users')}

    def sheets(self, data):
        wb = openpyxl.load_workbook(io.BytesIO(data))
        return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}

    def test_changes(self):
        ch = app.purchasing_changes(BEFORE, AFTER)
        shipped = {(l['item_code'], l['type']): l for l in ch['shipped']}
        self.assertEqual(set(shipped), {('RSV0100', 'Fully shipped'), ('ES0300', 'Partially shipped')})
        self.assertEqual((shipped['ES0300', 'Partially shipped']['before'],
                          shipped['ES0300', 'Partially shipped']['shipped']), (50, 30))
        dates = {l['item_code']: l for l in ch['date_changes']}
        self.assertEqual([l['item_code'] for l in ch['date_changes']], ['ACSVL', 'GASK0080TD', 'UMC0100'])
        self.assertEqual((dates['ACSVL']['est_days'], dates['ACSVL']['qty']), (6, 36))      # split lots added up
        self.assertEqual((dates['GASK0080TD']['est_days'], dates['GASK0080TD']['ship_days']), (-3, 4))
        self.assertEqual((dates['UMC0100']['est_days'], dates['UMC0100']['est_note']), (None, 'Remark changed'))
        self.assertEqual([l['item_code'] for l in ch['new']], ['APSSSR0150'])
        self.assertEqual([(m['item_code'], m['from'], m['to']) for m in ch['moves']],
                         [('DFC30PF', 'MELBOURNE 36', 'FIJI 36')])

    def test_split_lots_stay_separate_rows(self):
        # real case: FIJI DPL2636 / PO-4502 RSV030016FLFL on two rows (5 + 1) left the schedule
        before = {'FIJI': [H, ['DPL2636', 'PO-4502', 'JS', 'RSV030016FLFL', 'DN300 Gate Valve', '5', '2026/11/15', '', '1'],
                               ['DPL2636', 'PO-4502', 'JS', 'RSV030016FLFL', 'DN300 Gate Valve', '1', '2026/11/20', '', '1']]}
        after = {'FIJI': [H, ['DPL2700', 'PO-4700', 'JS', 'RSV010016FLFL', 'DN100 Gate Valve', '7', '2026/12/01', '', '1'],
                              ['DPL2700', 'PO-4700', 'JS', 'RSV010016FLFL', 'DN100 Gate Valve', '3', '2026/12/08', '', '1']]}
        ch = app.purchasing_changes(before, after, inspections=app.SharedReports({}))
        self.assertEqual([(l['dpl'], l['before'], l['shipped'], l['est']) for l in ch['shipped']],
                         [('DPL2636', 5, 5, '2026/11/15'), ('DPL2636', 1, 1, '2026/11/20')])
        self.assertEqual([(l['dpl'], l['qty'], l['est']) for l in ch['new']],
                         [('DPL2700', 7, '2026/12/01'), ('DPL2700', 3, '2026/12/08')])

    def test_workbook_is_readable_and_has_no_prices(self):
        with mock.patch.object(app, 'china_today', return_value=__import__('datetime').date(2026, 10, 9)):
            data, filename, _ch, upload = app.purchasing_export()
        self.assertEqual(filename, 'Comparison Sheet 2026-10-09.xlsx')            # export day, not upload day
        s = self.sheets(data)
        self.assertEqual(list(s), ['Summary', 'Shipped', 'Shipped without a QA report', 'No QA report - all weeks',
                                   'Quantity Changes', 'Date Changes', 'New Lines', 'Region Moves'])
        flat = str(s)
        self.assertFalse(any('一' <= ch <= '鿿' for ch in flat), 'English only')
        self.assertNotIn('99', flat.replace('2026', ''))          # unit price never exported
        self.assertNotIn('unit price', flat.lower())
        summary = s['Summary']
        self.assertIn('Production Schedule 08.10.xlsx (applied 2026-10-08 08:00 UTC)', flat)
        self.assertIn('Production Schedule 01.10.xlsx (applied 2026-10-01 08:00 UTC)', flat)
        counts = {r[0]: r[1] for r in summary if r and r[1] is not None and isinstance(r[1], int)}
        self.assertEqual(counts['Fully shipped (line left the schedule)'], 1)
        self.assertEqual(counts['Partially shipped (quantity went down)'], 1)
        self.assertEqual(counts['Est. completion delayed'], 1)
        self.assertEqual(counts['Est. completion earlier'], 1)
        self.assertEqual(counts['New lines'], 1)
        self.assertEqual(s['Shipped'][1][:3], ['Fully shipped', 'MELBOURNE', 'DPL1'])
        self.assertEqual(s['Shipped'][2][7:10], [50, 20, 30])
        self.assertEqual(s['Shipped'][0][10], 'QA Report')
        self.assertEqual([r[10] for r in s['Shipped'][1:]], ['No', 'Yes'])     # RSV0100 has no report
        self.assertEqual(counts['Shipped without a QA report'], 1)
        sheet_of = {r[0]: r[2] for r in summary if r and len(r) > 2 and isinstance(r[1], int)}
        self.assertEqual(sheet_of['Shipped without a QA report'], 'Shipped without a QA report')
        no_qa = s['Shipped without a QA report']
        self.assertEqual(no_qa[0][:3], ['Type', 'Region', 'DPL'])
        self.assertNotIn('QA Report', no_qa[0])
        self.assertEqual(len(no_qa), 2)                                          # header + the one line
        self.assertEqual(no_qa[1][:3], [r for r in s['Shipped'][1:] if r[10] == 'No'][0][:3])
        by_region = next(i for i, r in enumerate(summary) if r and r[0] == 'By region')
        self.assertEqual(summary[by_region][3], 'No QA report')
        self.assertEqual(sum(r[3] for r in summary[by_region + 1:] if r and isinstance(r[3], int)), 1)
        tab = openpyxl.load_workbook(io.BytesIO(data))['Shipped without a QA report'].sheet_properties.tabColor
        self.assertEqual(tab.rgb[-6:], 'B91C1C')
        red = openpyxl.load_workbook(io.BytesIO(data))['Shipped'].cell(2, 11)
        self.assertEqual(red.font.color.rgb[-6:], 'B91C1C')
        dc = s['Date Changes']
        self.assertEqual(dc[1][4], 'ACSVL')
        self.assertEqual((dc[1][9], dc[1][10]), ('+6', 'Delayed 6 d'))
        self.assertEqual((dc[2][9], dc[2][13]), ('-3', '+4'))
        self.assertEqual(s['Region Moves'][1][:3], ['DPL6', 'PO-6', 'XM'])

    def test_all_weeks_sheet_lists_every_shipped_line_still_without_a_report(self):
        rows = (('MELBOURNE|PO-1|RSV0100', 'MELBOURNE', 'DPL1', 'RSV0100', '10', '2026-10-08 16:00:00', 0, 0),
                ('QLD|PO-9|OLD0001', 'QLD', 'DPL9', 'OLD0001', '4', '2026-09-20 16:00:00', 0, 0),      # earlier week
                ('QLD|PO-10|DONE001', 'QLD', 'DPL10', 'DONE001', '2', '2026-09-20 16:00:00', 1, 0),    # report in
                ('QLD|PO-11|SHUT001', 'QLD', 'DPL11', 'SHUT001', '3', '2026-09-20 16:00:00', 0, 1),    # closed
                ('FIJI|PO-12|LATE001', 'FIJI', 'DPL12', 'LATE001', '5', '2026-10-01 16:00:00', 0, 0))  # report now
        with db_conn() as conn:
            for key, sheet, dpl, item, quantity, shipped, completed, closed in rows:
                conn.execute('INSERT INTO outstanding_jobs (job_key, sheet, order_number, item_code, item_desc, '
                             'supplier, quantity, est_completion, shipped_at, completed, closed) '
                             'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                             (key, sheet, dpl, item, 'Desc ' + item, 'JS', quantity, '2026/9/1', shipped,
                              completed, closed))
        cache = app.load_json(app.INSPECTIONS_CACHE, {})
        cache['FIJI|PO-12|LATE001'] = [{'result': 'Pass'}]
        app.save_json(app.INSPECTIONS_CACHE, cache)
        with mock.patch.object(app, 'china_today', return_value=__import__('datetime').date(2026, 10, 9)):
            data, _name, changes, _upload = app.purchasing_export()
        self.assertEqual([l['key'] for l in changes['open_no_report']],
                         ['MELBOURNE|PO-1|RSV0100', 'QLD|PO-9|OLD0001'])
        s = self.sheets(data)
        sheet = s['No QA report - all weeks']
        self.assertEqual(sheet[0][-3:], ['Shipped (left the schedule)', 'Days Waiting', 'In This Comparison'])
        self.assertEqual(sheet[1][:3], ['MELBOURNE', 'DPL1', 'PO-1'])
        self.assertEqual(sheet[1][6], 10)
        self.assertEqual(sheet[1][8:], ['2026-10-08', 1, 'Yes'])          # shipped in this comparison
        self.assertEqual(sheet[2][:3], ['QLD', 'DPL9', 'PO-9'])
        self.assertEqual(sheet[2][8:], ['2026-09-20', 19, None])          # from an earlier week
        counts = {r[0]: r[1] for r in s['Summary'] if r and isinstance(r[1], int)}
        self.assertEqual(counts['Still no QA report (all weeks, as of today)'], 2)
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual(wb['No QA report - all weeks'].cell(3, 10).font.color.rgb[-6:], 'B91C1C')   # 19 days
        self.assertEqual(wb['No QA report - all weeks'].cell(2, 10).font.color.rgb[-6:], '1A3A5C')   # 1 day
        with db_conn() as conn:
            conn.execute('DELETE FROM outstanding_jobs')
        empty = self.sheets(app.purchasing_export()[0])['No QA report - all weeks']
        self.assertEqual(empty[1][0], 'No shipped line is waiting for a QA report')

    def test_no_qa_report_button_exports_every_open_line(self):
        with db_conn() as conn:
            for key, sheet, dpl, item, shipped, completed, closed in (
                    ('QLD|PO-9|OLD0001', 'QLD', 'DPL9', 'OLD0001', '2026-09-20 16:00:00', 0, 0),
                    ('MELBOURNE|PO-1|RSV0100', 'MELBOURNE', 'DPL1', 'RSV0100', '2026-10-08 16:00:00', 0, 0),
                    ('QLD|PO-10|DONE001', 'QLD', 'DPL10', 'DONE001', '2026-09-20 16:00:00', 1, 0),
                    ('QLD|PO-11|SHUT001', 'QLD', 'DPL11', 'SHUT001', '2026-09-20 16:00:00', 0, 1)):
                conn.execute('INSERT INTO outstanding_jobs (job_key, sheet, order_number, item_code, item_desc, '
                             'supplier, quantity, est_completion, shipped_at, completed, closed) '
                             'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                             (key, sheet, dpl, item, '=cmd ' + item, 'JS', '6', '2026/9/1', shipped, completed, closed))
        for name in ('boss', 'hq1', 'yu'):                       # every role that sees the schedule page
            user = self.client(name)
            self.assertIn('/export/no-qa-report.xlsx', user.get('/').get_data(as_text=True))
            with mock.patch.object(app, 'china_today', return_value=__import__('datetime').date(2026, 10, 9)):
                r = user.get('/export/no-qa-report.xlsx')
            self.assertEqual(r.status_code, 200)
            self.assertIn('No QA Report 2026-10-09.xlsx', r.headers['Content-Disposition'])
            rows = [list(row) for row in openpyxl.load_workbook(io.BytesIO(r.data)).active.iter_rows(values_only=True)]
            self.assertEqual(len(rows), 3)                       # header + two open lines
            self.assertEqual(rows[1][:3], ['MELBOURNE', 'DPL1', 'PO-1'])   # schedule order: MELBOURNE first
            self.assertEqual(rows[1][6], 6)
            self.assertEqual(rows[1][8:], ['2026-10-08', 1])
            self.assertEqual(rows[2][:3], ['QLD', 'DPL9', 'PO-9'])
            self.assertEqual(rows[2][9], 19)
            self.assertFalse(str(rows[1][5]).startswith('='))    # formula-injection guard
        self.assertEqual(app.app.test_client().get('/export/no-qa-report.xlsx').status_code, 302)
        with db_conn() as conn:
            conn.execute('DELETE FROM outstanding_jobs')
        rows = list(openpyxl.load_workbook(io.BytesIO(self.client('boss').get('/export/no-qa-report.xlsx').data))
                    .active.iter_rows(values_only=True))
        self.assertIn(rows[1][0], ('No shipped line is waiting for a QA report', '没有缺 QA 报告的出货行'))

    def test_earlier_upload_compares_with_the_one_before_it(self):
        third = os.path.join(app.HISTORY_DIR, '20261015-080000-000000')
        os.makedirs(third)
        app.save_json(os.path.join(third, 'replaced_schedule.json'), AFTER)    # state after the 08.10 upload
        app.save_json(os.path.join(third, 'meta.json'), {'filename': 'Production Schedule 15.10.xlsx', 'applied_at': '2026-10-15 08:00'})
        app.save_json(app.CURRENT_FILE, AFTER)                                   # nothing changed on 15.10
        uploads = app.schedule_upload_history()
        self.assertEqual([u['id'] for u in uploads], ['20261015-080000-000000', '20261008-080000-000000'])
        _data, _name, latest, upload = app.purchasing_export()
        self.assertEqual((upload['id'], latest['shipped'], latest['date_changes']), ('20261015-080000-000000', [], []))
        _data, _name, earlier, upload = app.purchasing_export('20261008-080000-000000')
        self.assertEqual(upload['id'], '20261008-080000-000000')
        self.assertEqual(len(earlier['shipped']), 2)
        self.assertEqual(upload['previous']['filename'], 'Production Schedule 01.10.xlsx')

    def add_third_upload(self):
        third = os.path.join(app.HISTORY_DIR, '20261015-080000-000000')
        os.makedirs(third)
        app.save_json(os.path.join(third, 'replaced_schedule.json'), AFTER)    # state after the 08.10 upload
        app.save_json(os.path.join(third, 'meta.json'), {'filename': 'Production Schedule 15.10.xlsx', 'applied_at': '2026-10-15 08:00'})
        later = {k: [r for r in rows if r[0] != 'DPL2'] for k, rows in AFTER.items()}   # DPL2 shipped on 15.10
        app.save_json(app.CURRENT_FILE, later)

    def test_compare_any_two_schedules(self):
        self.add_third_upload()
        self.assertEqual([v['id'] for v in app.schedule_versions()],
                         ['20261015-080000-000000', '20261008-080000-000000', '20261001-080000-000000'])
        # 01.10 -> 15.10 spans two uploads: DPL1 and DPL2 both left the schedule
        data, _name, ch, new = app.purchasing_export('20261015-080000-000000', '20261001-080000-000000')
        self.assertEqual(new['id'], '20261015-080000-000000')
        self.assertEqual(sorted(l['dpl'] for l in ch['shipped'] if l['type'] == 'Fully shipped'), ['DPL1', 'DPL2'])
        flat = str(self.sheets(data)['Summary'])
        self.assertIn('Production Schedule 01.10.xlsx (applied 2026-10-01 08:00 UTC)', flat)
        self.assertIn('Production Schedule 15.10.xlsx (applied 2026-10-15 08:00 UTC)', flat)
        # order of the two choices does not matter
        _d, _n, swapped, new = app.purchasing_export('20261001-080000-000000', '20261015-080000-000000')
        self.assertEqual((new['id'], swapped['shipped']), ('20261015-080000-000000', ch['shipped']))
        # 08.10 -> 15.10 is only the last upload's change
        _d, _n, last, _u = app.purchasing_export('20261015-080000-000000', '20261008-080000-000000')
        self.assertEqual([l['dpl'] for l in last['shipped']], ['DPL2'])
        self.assertIsNone(app.purchasing_export('20261015-080000-000000', '20261015-080000-000000'))
        self.assertIsNone(app.purchasing_export('20261015-080000-000000', 'nope'))

    def test_compare_two_schedules_download(self):
        self.add_third_upload()
        boss = self.client('boss')
        page = boss.get('/').get_data(as_text=True)
        self.assertIn('name="base"', page)
        self.assertIn('<option value="20261008-080000-000000" selected>', page)    # default: latest vs the one before
        r = boss.get('/export/purchasing.xlsx?base=20261001-080000-000000&upload=20261015-080000-000000')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Production Schedule 01.10.xlsx', str(self.sheets(r.data)['Summary']))
        r = boss.get('/export/purchasing.xlsx?base=20261015-080000-000000&upload=20261015-080000-000000')
        self.assertEqual(r.status_code, 302)
        with boss.session_transaction() as sess:
            self.assertRegex(str(sess.get('_flashes')), '请选择两个不同的排期|Choose two different schedules')
        self.assertEqual(self.client('hq1').get('/export/purchasing.xlsx?base=20261001-080000-000000').status_code, 403)

    def test_needs_two_uploads(self):
        shutil.rmtree(os.path.join(app.HISTORY_DIR, '20261008-080000-000000'))
        self.assertIsNone(app.purchasing_export())

    def client(self, name):
        c = app.app.test_client()
        with c.session_transaction() as s:
            s['user_id'] = self.ids[name]
            s['_csrf_token'] = 'tok'
        return c

    def test_download_permissions_and_e_mail(self):
        r = self.client('boss').get('/export/purchasing.xlsx')
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r.headers['Content-Disposition'], r'filename="Comparison Sheet \d{4}-\d{2}-\d{2}\.xlsx"')
        for other in ('hq1', 'yu'):                                  # admin only
            self.assertEqual(self.client(other).get('/export/purchasing.xlsx').status_code, 403)
            self.assertNotIn('/export/purchasing.xlsx', self.client(other).get('/').get_data(as_text=True))
        self.assertEqual(self.client('boss').get('/export/purchasing.xlsx?upload=nope').status_code, 302)
        page = self.client('boss').get('/').get_data(as_text=True)
        self.assertIn('/export/purchasing.xlsx', page)
        self.assertIn('<option value="20261008-080000-000000">2026-10-08 08:00 UTC · Production Schedule 08.10.xlsx', page)
        # the schedule the first upload produced can be the "from" side (selected by default)
        self.assertIn('<option value="20261001-080000-000000" selected>2026-10-01 08:00 UTC · Production Schedule 01.10.xlsx', page)
        self.assertEqual(self.client('boss').get('/export/purchasing.xlsx?upload=20261008-080000-000000').status_code, 200)
        self.assertNotIn('/export/purchasing.xlsx', self.client('yu').get('/').get_data(as_text=True))

        boss = self.client('boss')
        boss.post('/settings', data={'_csrf_token': 'tok', 'purchasing_emails': 'buy@example.com, bad'})
        self.assertEqual(app.load_config()['purchasing_emails'], 'buy@example.com')
        sent = []
        with mock.patch.object(app, '_smtp_send', side_effect=lambda *a, **k: (sent.append((a, k)), (True, 'ok'))[1]):
            boss.post('/settings/purchasing-send', data={'_csrf_token': 'tok'})
        (subject, body, to), kw = sent[0]
        self.assertEqual(to, ['buy@example.com'])
        self.assertIn('2 shipped, 3 date changes', subject)
        self.assertIn('Fully shipped: 1', body)
        self.assertFalse(any('一' <= ch <= '鿿' for ch in subject + body))   # English only
        self.assertTrue(kw['attachments'][0][0].endswith('.xlsx'))
        self.assertEqual(self.client('hq1').post('/settings/purchasing-send', data={'_csrf_token': 'tok'}).status_code, 403)


if __name__ == '__main__':
    unittest.main()
