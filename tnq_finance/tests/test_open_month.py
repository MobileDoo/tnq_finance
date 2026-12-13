from datetime import date, timedelta

from odoo import fields
from odoo.tests import tagged

from .common import OptFinanceCommon

MID_OCTOBER = date(2026, 10, 15)


@tagged('post_install', '-at_install')
class TestOpenMonth(OptFinanceCommon):
    """A month computed before its end: figures up to the computation day."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d1.tnq_finance_mode = 'autonomous'
        cls.b_charge = cls.env.ref('tnq_finance.bucket_charge_default')

    def _compute_on(self, day):
        period = self.period.with_context(tnq_finance_today=day)
        period.action_reset_draft()
        period.action_compute()

    def _charge(self, name):
        return self.lines(source='charge', line_type='cost', department_id=self.d1).filtered(
            lambda l: l.label.startswith(name))

    def test_closed_month_not_partial(self):
        self.assertEqual(self.period.as_of, date(2026, 10, 31))
        self.assertFalse(self.period.is_partial)
        self.assertFalse(self.report(self.u_exec)['partial_as_of'])

    def test_open_month_prorates_monthly_charges(self):
        Rule = self.env['tnq.finance.charge.rule']
        Rule.create({'name': 'HR', 'bucket_id': self.b_charge.id, 'basis': 'per_head', 'rate': 1000})
        Rule.create({'name': 'Levy', 'bucket_id': self.b_charge.id, 'basis': 'percent', 'rate': 10})
        self.recompute()
        self.assertEqual(self._charge('HR').amount, 4000.0)
        self.assertEqual(self._charge('Levy').amount, 300.0)
        self._compute_on(MID_OCTOBER)
        self.assertEqual(self.period.as_of, MID_OCTOBER)
        self.assertTrue(self.period.is_partial)
        self.assertAlmostEqual(self._charge('HR').amount, 1935.48, places=2)  # 4000 x 15 / 31
        self.assertIn('15/31', self._charge('HR').label)
        # percent charges follow the revenue already booked: never prorated
        self.assertEqual(self._charge('Levy').amount, 300.0)
        fee = self.lines(source='charge', line_type='revenue', department_id=False)
        self.assertAlmostEqual(sum(fee.mapped('amount')), 2235.48, places=2)

    def test_open_month_bench_capacity_stops_today(self):
        self.company.tnq_finance_bench_mode = 'capacity'
        self.d1.tnq_finance_delivery = True
        self.recompute()
        full = self.amount(bucket_id=self.b_bench, source='capacity')
        self._compute_on(MID_OCTOBER)
        partial = self.amount(bucket_id=self.b_bench, source='capacity')
        self.assertGreater(partial, 0)
        self.assertLess(partial, full * 0.6)

    def test_publish_recomputes_provisional_snapshot(self):
        self._compute_on(MID_OCTOBER)
        self.assertTrue(self.period.is_partial)
        self.period.with_context(tnq_finance_today=date(2026, 11, 2)).action_publish()
        self.assertEqual(self.period.state, 'published')
        self.assertEqual(self.period.as_of, date(2026, 10, 31))
        self.assertFalse(self.period.is_partial)
        self.assertTrue(any('stopped before' in body for body in self.period.message_ids.mapped('body')))

    def test_publish_open_month_warns(self):
        self._compute_on(MID_OCTOBER)
        self.period.with_context(tnq_finance_today=MID_OCTOBER).action_publish()
        self.assertTrue(self.period.is_partial)
        self.assertTrue(any('provisional' in body for body in self.period.message_ids.mapped('body')))

    def test_report_flags_provisional_month(self):
        self._compute_on(MID_OCTOBER)
        data = self.report(self.u_exec)
        self.assertTrue(data['partial_as_of'])
        month = next(m for m in data['months'] if m['period_id'] == self.period.id)
        self.assertTrue(month['partial'])


@tagged('post_install', '-at_install')
class TestSuspenseReminders(OptFinanceCommon):
    """Deadline, escalation and executive to-dos of unconfirmed / rejected revenue entries."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.d1.tnq_finance_mode = 'autonomous'
        cls.company.tnq_finance_confirm_days = 3
        cls.u_mgr2 = env['res.users'].create({
            'name': 'fin_mgr2', 'login': 'fin_mgr2',
            'group_ids': [(6, 0, [env.ref('tnq_base.group_manager').id, env.ref('project.group_project_user').id])]})
        cls.d2.manager_id = env['hr.employee'].create({'name': 'Mgr2', 'user_id': cls.u_mgr2.id})
        cls.Entry = env['tnq.finance.revenue.entry']

    def _entry(self):
        self.env['account.analytic.line'].create({
            'name': 'cross work', 'project_id': self.p3.id, 'employee_id': self.e1.id, 'unit_amount': 10,
            'date': self.DAY})
        self.recompute()
        entry = self.Entry.search([('origin', '=', 'timesheet'), ('seller_department_id', '=', self.d1.id)])
        self.assertEqual(entry.state, 'to_confirm')
        return entry

    def _todos(self, entry, user=None):
        activities = entry.activity_ids
        return activities.filtered(lambda a: a.user_id == user) if user else activities

    def test_confirmation_deadline(self):
        entry = self._entry()
        todo = self._todos(entry, self.u_mgr2)
        self.assertEqual(len(todo), 1)
        self.assertEqual(todo.date_deadline, fields.Date.context_today(entry) + timedelta(days=3))

    def test_overdue_entry_escalated_once(self):
        entry = self._entry()
        executive = entry._tnq_executive_user()
        self.assertTrue(executive)
        self.Entry._cron_tnq_escalate_overdue()
        self.assertFalse(entry.escalated_on, "not overdue yet")
        entry.write({'submitted_on': fields.Datetime.now() - timedelta(days=4)})
        escalated = self.Entry._cron_tnq_escalate_overdue()
        self.assertIn(entry, escalated)
        self.assertTrue(entry.escalated_on)
        self.assertEqual(len(self._todos(entry, executive)), 1)
        self.assertEqual(len(self._todos(entry, self.u_mgr2)), 1, "the buyer keeps its own to-do")
        self.assertFalse(self.Entry._cron_tnq_escalate_overdue(), "escalated only once")
        self.assertTrue(entry.with_user(self.u_exec).search_count([('id', '=', entry.id), ('escalated_on', '!=', False)]))
        # the buyer confirms: every to-do is closed
        entry.with_user(self.u_mgr2).action_confirm()
        self.assertFalse(entry.activity_ids)

    def test_rejection_goes_to_executive(self):
        entry = self._entry()
        executive = entry._tnq_executive_user()
        entry.with_user(self.u_mgr2).action_reject(reason='Not ours')
        self.assertFalse(self._todos(entry, self.u_mgr2))
        todo = self._todos(entry, executive)
        self.assertEqual(len(todo), 1)
        self.assertEqual(todo.summary, 'Resolve the suspense item')
        entry.with_user(self.u_exec).action_assign_to_buyer()
        self.assertFalse(entry.activity_ids)

    def test_adjust_restarts_the_clock(self):
        entry = self._entry()
        entry.write({'submitted_on': fields.Datetime.now() - timedelta(days=4)})
        self.Entry._cron_tnq_escalate_overdue()
        self.assertTrue(entry.escalated_on)
        entry.with_user(self.u_exec).action_adjust(150)
        self.assertFalse(entry.escalated_on)
        self.assertEqual(len(self._todos(entry, self.u_mgr2)), 1)
