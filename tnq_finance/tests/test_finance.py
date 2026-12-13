from datetime import datetime, time, timedelta

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import OptFinanceCommon


@tagged('post_install', '-at_install')
class TestFinanceEngine(OptFinanceCommon):

    def test_revenue_from_invoices(self):
        rev = dict(line_type='revenue')
        self.assertEqual(self.amount(project_id=self.p1, **rev), 2200.0)
        self.assertEqual(self.amount(project_id=self.p2, **rev), 800.0)  # 1000 - credit note 200
        self.assertEqual(self.amount(project_id=self.p3, **rev), 800.0)
        unassigned = self.lines(line_type='revenue').filtered(lambda l: not l.project_id)
        self.assertEqual(sum(unassigned.mapped('amount')), 100.0)
        self.assertEqual(self.period.total_revenue, 3900.0)  # draft invoice ignored

    def test_labor_at_standard_rate(self):
        labor = self.lines(project_id=self.p1, bucket_id=self.b_labor)
        # lead: job+grade 25 * 1.2 = 30 -> 300; e1: grade 20 -> 400; e2: generic 10 -> 100
        self.assertEqual(sum(labor.mapped('amount')), 800.0)
        self.assertEqual(sum(labor.mapped('hours')), 40.0)
        self.assertEqual(self.amount(project_id=self.p2, bucket_id=self.b_labor), 100.0)
        self.assertEqual(self.amount(project_id=self.p3, bucket_id=self.b_labor), 100.0)
        info = self.lines(project_id=self.p1, line_type='info')
        self.assertEqual(info.headcount, 3)

    def test_direct_other_from_bills(self):
        self.assertEqual(self.amount(project_id=self.p2, bucket_id=self.b_sub, allocated=False), 300.0)

    def test_overhead_totals_preserved(self):
        self.assertEqual(self.amount(bucket_id=self.b_office), 500.0)
        self.assertEqual(self.amount(bucket_id=self.b_hr), 300.0)
        self.assertEqual(self.amount(bucket_id=self.b_mgmt), 120.0)
        self.assertEqual(self.amount(bucket_id=self.b_sales), 90.0)
        # management was entered for D2: it all stays in D2 (allocated to P3)
        self.assertEqual(self.amount(bucket_id=self.b_mgmt, project_id=self.p3), 120.0)
        # nothing of the overhead is lost: revenue - all costs = net result
        lines = self.lines()
        revenue = sum(lines.filtered(lambda l: l.line_type == 'revenue').mapped('amount'))
        cost = sum(lines.filtered(lambda l: l.line_type == 'cost').mapped('amount'))
        self.assertAlmostEqual(self.period.total_result, revenue - cost)
        # labor 1000 + bench 80 + sub 300 + overhead 1010 + variance 1020
        self.assertAlmostEqual(cost, 1000 + 80 + 300 + 1010 + 1020, places=2)

    def _office_by_department(self):
        return {d: self.amount(bucket_id=self.b_office, department_id=d) for d in (self.d1, self.d2, self.d_hr)}

    def test_allocation_headcount_default(self):
        split = self._office_by_department()
        # headcount D1 4, D2 2 (E3, Mem), DHR 1
        self.assertAlmostEqual(split[self.d1], 500 * 4 / 7, delta=0.02)
        self.assertAlmostEqual(split[self.d2], 500 * 2 / 7, delta=0.02)
        self.assertAlmostEqual(sum(split.values()), 500.0, places=2)
        # D1 -> projects by billable hours (P1 40 h, P2 5 h; internal PI excluded)
        p1 = self.amount(bucket_id=self.b_office, project_id=self.p1)
        p2 = self.amount(bucket_id=self.b_office, project_id=self.p2)
        self.assertAlmostEqual(p1 + p2, split[self.d1], places=2)
        self.assertAlmostEqual(p1, split[self.d1] * 40 / 45, delta=0.02)
        self.assertFalse(self.amount(bucket_id=self.b_office, project_id=self.pi))
        # DHR has no project: stays at department level
        dhr = self.lines(bucket_id=self.b_office, department_id=self.d_hr)
        self.assertFalse(dhr.project_id)

    def _rule(self, **vals):
        return self.env['tnq.finance.allocation.rule'].create(dict({'name': 'R', 'bucket_id': self.b_office.id}, **vals))

    def test_allocation_hours(self):
        self._rule(basis='hours')
        self.recompute()
        split = self._office_by_department()
        self.assertAlmostEqual(split[self.d1], 500 * 45 / 55, delta=0.02)
        self.assertAlmostEqual(split[self.d2], 500 * 10 / 55, delta=0.02)
        self.assertFalse(split[self.d_hr])

    def test_allocation_revenue(self):
        self._rule(basis='revenue', project_basis='revenue')
        self.recompute()
        split = self._office_by_department()
        self.assertAlmostEqual(split[self.d1], 500 * 3000 / 3800, delta=0.02)
        p1 = self.amount(bucket_id=self.b_office, project_id=self.p1)
        self.assertAlmostEqual(p1, split[self.d1] * 2200 / 3000, delta=0.02)

    def test_allocation_fixed_and_targets(self):
        self._rule(basis='fixed', line_ids=[(0, 0, {'department_id': self.d1.id, 'percentage': 70}),
                                            (0, 0, {'department_id': self.d2.id, 'percentage': 30})],
                   project_basis='none')
        self.recompute()
        split = self._office_by_department()
        self.assertEqual(split[self.d1], 350.0)
        self.assertEqual(split[self.d2], 150.0)
        # project basis 'none': kept at department level
        self.assertFalse(self.lines(bucket_id=self.b_office).project_id)
        with self.assertRaises(ValidationError):
            self._rule(basis='fixed', line_ids=[(0, 0, {'department_id': self.d1.id, 'percentage': 50})])

    def test_allocation_target_departments(self):
        self._rule(basis='headcount', department_ids=[(6, 0, (self.d1 | self.d2).ids)])
        self.recompute()
        split = self._office_by_department()
        self.assertAlmostEqual(split[self.d1], 500 * 4 / 6, delta=0.02)
        self.assertFalse(split[self.d_hr])

    def test_bench_timesheet_mode(self):
        bench = self.lines(bucket_id=self.b_bench)
        self.assertAlmostEqual(sum(bench.mapped('amount')), 80.0)  # 8 h internal x generic 10
        self.assertEqual(bench.department_id, self.d1)
        self.assertEqual(bench.project_id, self.p1 | self.p2)  # allocated to D1 projects by hours

    def test_bench_capacity_mode(self):
        self.company.tnq_finance_bench_mode = 'capacity'
        self.d1.tnq_finance_delivery = True
        self.recompute()
        start = datetime.combine(self.MONTH, time.min)
        end = datetime.combine(self.period.date_to + timedelta(days=1), time.min)
        employees = self.e_mgr | self.e_lead | self.e1 | self.e2 | self.e3  # D1 staff + E3 (billable hours)
        capacity = employees._get_work_days_data_batch(start, end)
        rates = {self.e_mgr: 10, self.e_lead: 30, self.e1: 20, self.e2: 10, self.e3: 10}
        billable = {self.e_mgr: 0, self.e_lead: 10, self.e1: 25, self.e2: 10, self.e3: 10}
        expected = sum(max(capacity[e.id]['hours'] - billable[e], 0) * rates[e] for e in employees)
        self.assertGreater(expected, 0)
        self.assertAlmostEqual(self.amount(bucket_id=self.b_bench), round(expected, 2), delta=0.05)
        # HR / back-office staff are not delivery staff: no bench for DHR
        self.assertFalse(self.lines(bucket_id=self.b_bench, department_id=self.d_hr))

    def test_labor_variance(self):
        variance = self.lines(bucket_id=self.b_variance)
        self.assertEqual(len(variance), 1)
        self.assertFalse(variance.project_id or variance.department_id)
        # real payroll 2000 (manual) + 100 (payroll account) - standard 800 + 100 + 100 + bench 80
        self.assertEqual(variance.amount, 1020.0)
        # payroll account entry is not counted as overhead
        self.assertFalse(self.lines(account_id=self.acc_payroll).filtered(lambda l: l.bucket_id != self.b_variance))

    def test_accrual(self):
        self.company.write({'tnq_finance_accrual': True, 'tnq_finance_sale_rate': 100.0})
        self.recompute()
        accrued = self.lines(project_id=self.p1, source='accrual')
        self.assertEqual(accrued.amount, 40 * 100 - 2200)
        self.assertFalse(self.lines(project_id=self.p2, source='accrual'))  # fixed price

    def test_workflow_and_rights(self):
        self.assertEqual(self.period.state, 'computed')
        with self.assertRaises(AccessError):
            self.period.with_user(self.u_mgr).action_publish()
        self.period.with_user(self.u_exec).action_publish()
        self.assertEqual(self.period.state, 'published')
        self.assertEqual(self.period.published_by_id, self.u_exec)
        self.assertIn('published', self.period.message_ids[0].body)
        with self.assertRaises(UserError):
            self.period.action_compute()  # published: reset first
        with self.assertRaises(AccessError):
            self.period.with_user(self.u_mgr).action_reset_draft()
        self.period.with_user(self.u_exec).action_reset_draft()
        self.assertEqual(self.period.state, 'draft')
        self.assertIn('reset to draft', self.period.message_ids[0].body)
        with self.assertRaises(UserError):
            self.period.action_publish()  # draft cannot be published

    def test_constraints(self):
        with self.assertRaises(ValidationError):
            self.b_labor.leader_visibility = 'lump'
        with self.assertRaises(ValidationError):
            self.b_variance.manager_visibility = 'amount'
        with self.assertRaises(ValidationError):
            self.env['tnq.finance.manual.cost'].create({'month': self.MONTH, 'bucket_id': self.b_variance.id,
                                                        'amount': 1, 'project_id': self.p1.id})
        cost = self.env['tnq.finance.manual.cost'].create({'month': '2026-10-20', 'bucket_id': self.b_hr.id,
                                                           'amount': 1})
        self.assertEqual(str(cost.month), '2026-10-01')


@tagged('post_install', '-at_install')
class TestFinanceVisibility(OptFinanceCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # leader: office amount-only, HR lumped, sales hidden; manager: office in detail
        cls.b_office.write({'leader_visibility': 'amount', 'manager_visibility': 'detail'})
        cls.b_hr.write({'leader_visibility': 'lump', 'manager_visibility': 'amount'})
        cls.b_sales.write({'leader_visibility': 'hidden', 'manager_visibility': 'amount'})
        cls.period.action_reset_draft()
        cls.period.action_compute()
        cls.period.action_publish()
        # Managed departments are invisible to leaders and managers (finance autonomy): D1 becomes
        # autonomous after the snapshot so these visibility tests keep the managed-era figures.
        cls.d1.tnq_finance_mode = 'autonomous'

    def test_orm_access_denied(self):
        for user in (self.u_lead, self.u_mgr, self.u_mem):
            Line = self.env['tnq.finance.pnl.line'].with_user(user)
            with self.assertRaises(AccessError):
                Line.search([])
            with self.assertRaises(AccessError):
                Line.browse(self.period.sudo().line_ids[:1].id).read(['amount'])
            with self.assertRaises(AccessError):
                Line._read_group([], ['bucket_id'], ['amount:sum'])
        self.assertTrue(self.env['tnq.finance.pnl.line'].with_user(self.u_exec).search_count([]))
        with self.assertRaises(AccessError):
            self.env['tnq.finance.report'].with_user(self.u_mem).get_pnl_report('project')
        # configuration is executive-only
        with self.assertRaises(AccessError):
            self.env['tnq.finance.manual.cost'].with_user(self.u_mgr).search([])
        with self.assertRaises(AccessError):
            self.env['tnq.finance.cost.rate'].with_user(self.u_lead).search([])

    def test_published_only(self):
        self.period.action_reset_draft()
        self.period.action_compute()
        for user in (self.u_lead, self.u_mgr):
            report = self.report(user)
            self.assertFalse(report['months'])
            self.assertFalse(report['entities'])
            self.assertFalse(self.env['tnq.finance.period'].with_user(user).search([]))
        # executives see computed periods
        self.assertTrue(self.report(self.u_exec)['entities'])
        self.period.action_publish()
        self.assertTrue(self.report(self.u_lead)['entities'])
        self.assertEqual(self.env['tnq.finance.period'].with_user(self.u_lead).search([]), self.period)

    def test_scope(self):
        lead = self.report(self.u_lead)
        self.assertEqual({e['id'] for e in lead['entities']}, {self.p1.id, self.p2.id})
        self.assertFalse(self.report(self.u_lead, 'department')['entities'])
        with self.assertRaises(AccessError):
            self.report(self.u_lead, 'company')
        mgr_projects = self.report(self.u_mgr)
        self.assertNotIn(self.p3.id, {e['id'] for e in mgr_projects['entities']})
        self.assertIn(self.p1.id, {e['id'] for e in mgr_projects['entities']})
        self.assertEqual({e['id'] for e in self.report(self.u_mgr, 'department')['entities']}, {self.d1.id})
        exec_depts = self.report(self.u_exec, 'department')
        self.assertTrue({self.d1.id, self.d2.id} <= {e['id'] for e in exec_depts['entities']})
        # entity filter cannot widen the scope
        report = self.env['tnq.finance.report'].with_user(self.u_lead).get_pnl_report(
            'project', str(self.MONTH), [self.p3.id])
        self.assertFalse(report['entities'])

    def _exec_entity(self, record, scope='project'):
        return self.entity(self.report(self.u_exec, scope), record)

    def test_visibility_leader(self):
        p1 = self.entity(self.report(self.u_lead), self.p1)
        ex = self._exec_entity(self.p1)
        keys = [r['key'] for r in p1['overhead_rows']]
        self.assertIn('OFFICE', keys)          # amount
        self.assertNotIn('HR', keys)           # lumped
        self.assertNotIn('SALES', keys)        # hidden
        self.assertIn('lump', keys)
        office = next(r for r in p1['overhead_rows'] if r['key'] == 'OFFICE')
        self.assertNotIn('details', office)
        ex_rows = {r['key']: r['amount'] for r in ex['overhead_rows']}
        self.assertAlmostEqual(office['amount'], ex_rows['OFFICE'])
        lump = next(r for r in p1['overhead_rows'] if r['key'] == 'lump')
        self.assertAlmostEqual(lump['amount'], ex_rows['HR'] + ex_rows.get('MANAGEMENT', 0) + ex_rows.get('OTHER', 0)
                               + ex_rows.get('IT', 0))
        # hidden costs are still in totals: margins identical to the executive's
        self.assertAlmostEqual(p1['values']['gm2'], ex['values']['gm2'])
        self.assertAlmostEqual(p1['values']['gm1'], ex['values']['gm1'])
        self.assertTrue(p1['values']['has_hidden'])
        shown = sum(r['amount'] for r in p1['overhead_rows'])
        self.assertAlmostEqual(p1['values']['overhead'] - shown, ex_rows['SALES'], places=2)
        self.assertNotIn('labor_variance', p1['values'])
        # labels of lumped / hidden buckets never leak
        dump = str(self.report(self.u_lead))
        for name in ('HR & recruiting', 'Sales/BD', 'Recruiting', 'Pre-sales', 'Real payroll', 'Labor cost variance'):
            self.assertNotIn(name, dump)

    def test_visibility_manager_detail(self):
        p1 = self.entity(self.report(self.u_mgr), self.p1)
        office = next(r for r in p1['overhead_rows'] if r['key'] == 'OFFICE')
        self.assertTrue(office['details'])     # detail: sources visible
        hr = next(r for r in p1['overhead_rows'] if r['key'] == 'HR')
        self.assertNotIn('details', hr)        # amount
        self.assertIsNotNone(p1['values']['bench'])  # bench in detail for managers
        bench = p1['bench_rows'][0]
        self.assertIn('hours', bench)
        self.assertAlmostEqual(p1['values']['gm2'], self._exec_entity(self.p1)['values']['gm2'])
        self.assertNotIn('labor_variance', p1['values'])

    def test_visibility_executive(self):
        company = self.report(self.u_exec, 'company')
        total = company['entities'][0]
        self.assertEqual(total['values']['labor_variance'], 1020.0)
        self.assertAlmostEqual(total['values']['net'], total['values']['gm2'] - 1020.0)
        self.assertEqual(total['values']['revenue'], 3900.0)
        keys = {r['key'] for r in total['overhead_rows']}
        self.assertTrue({'OFFICE', 'HR', 'SALES', 'MANAGEMENT'} <= keys)
        self.assertTrue(all('details' in r for r in total['overhead_rows']))
        self.assertTrue(company['can_drilldown'])
        action = self.env['tnq.finance.report'].with_user(self.u_exec).action_open_entity_lines(
            'project', self.p1.id, str(self.MONTH))
        self.assertEqual(action['res_model'], 'tnq.finance.pnl.line')
        with self.assertRaises(AccessError):
            self.env['tnq.finance.report'].with_user(self.u_lead).action_open_entity_lines(
                'project', self.p1.id, str(self.MONTH))
        line = self.lines(project_id=self.p2, bucket_id=self.b_sub)
        sources = line.with_user(self.u_exec).action_open_sources()
        self.assertEqual(sources['res_model'], 'account.move.line')

    def test_bench_lumped_for_leader(self):
        p1 = self.entity(self.report(self.u_lead), self.p1)
        # bench is 'amount' for leaders by default: own row, no hours
        self.assertEqual(p1['bench_rows'][0]['key'], 'BENCH')
        self.assertNotIn('hours', p1['bench_rows'][0])
        self.b_bench.leader_visibility = 'lump'
        p1 = self.entity(self.report(self.u_lead), self.p1)
        self.assertFalse(p1['bench_rows'])
        self.assertIsNone(p1['values']['bench'])
        self.assertAlmostEqual(p1['values']['gm2'], self._exec_entity(self.p1)['values']['gm2'])

    def test_small_team_guard(self):
        report = self.report(self.u_lead)
        p2 = self.entity(report, self.p2)   # 1 person
        p1 = self.entity(report, self.p1)   # 3 people
        self.assertTrue(p2['guarded'])
        self.assertIsNone(p2['values']['direct_labor'])
        self.assertIsNone(p2['values']['direct_other'])
        self.assertIsNone(p2['values']['hours'])
        self.assertEqual([r['key'] for r in p2['direct_rows']], ['direct'])
        self.assertEqual(p2['values']['direct_total'], 400.0)
        self.assertFalse(p1['guarded'])
        self.assertEqual(p1['values']['direct_labor'], 800.0)
        # a total containing a guarded project is guarded too (no inference by subtraction)
        self.assertTrue(report['total']['guarded'])
        self.assertIsNone(report['total']['values']['direct_labor'])
        # executives are never guarded; setting governs the threshold
        self.assertFalse(self._exec_entity(self.p2)['guarded'])
        self.company.tnq_finance_min_team_size = 1
        self.assertFalse(self.entity(self.report(self.u_lead), self.p2)['guarded'])

    def test_previous_month_comparison(self):
        previous = self.env['tnq.finance.period'].create({'month': '2026-09-01'})
        previous.action_compute()
        previous.action_publish()
        ex = self.entity(self.report(self.u_exec), self.p1)
        self.assertEqual(ex['previous']['direct_labor'], 50 * 20.0)  # e1: 50 h in September
        self.assertTrue(any(r.get('previous') is not None for r in ex['direct_rows']))
        report = self.report(self.u_lead)
        self.assertEqual(report['previous_name'], '2026-09')
        p1 = self.entity(report, self.p1)
        self.assertEqual(p1['previous']['revenue'], 0.0)
        # in September P1 was a one-person project: guarded for the leader
        self.assertIsNone(p1['previous']['direct_labor'])

    def test_python_api(self):
        Line = self.env['tnq.finance.pnl.line']
        figures = Line.with_user(self.u_exec)._tnq_finance_figures('project', [self.p1.id], '2026-10-01', '2026-10-31')
        ex = self._exec_entity(self.p1)['values']
        self.assertEqual(figures['revenue'], 2200.0)
        self.assertAlmostEqual(figures['gm1'], ex['gm1'])
        self.assertAlmostEqual(figures['gm2'], ex['gm2'])
        self.assertAlmostEqual(figures['gm1_pct'], ex['gm1_pct'])
        self.assertEqual(figures['headcount'], 3)
        self.assertAlmostEqual(figures['revenue_per_head'], 2200 / 3, places=2)
        self.assertEqual(figures['months'], 1)
        # leader: in scope and published only
        lead = Line.with_user(self.u_lead)
        self.assertEqual(lead._tnq_finance_figures('project', self.p1, '2026-10-01', '2026-10-31')['revenue'], 2200.0)
        self.assertEqual(lead._tnq_finance_figures('project', [self.p3.id], '2026-10-01', '2026-10-31')['revenue'], 0)
        self.assertEqual(lead._tnq_finance_figures('company', [self.company.id], '2026-10-01', '2026-10-31')['revenue'], 0)
        mgr = Line.with_user(self.u_mgr)._tnq_finance_figures('department', [self.d1.id], '2026-10-01', '2026-10-31')
        self.assertEqual(mgr['revenue'], 3000.0)
        self.assertEqual(mgr['headcount'], 4)
        company = Line.sudo()._tnq_finance_figures('company', [], '2026-10-01', '2026-10-31')
        self.assertEqual(company['revenue'], 3900.0)
        self.period.action_reset_draft()
        self.period.action_compute()
        self.assertEqual(lead._tnq_finance_figures('project', [self.p1.id], '2026-10-01', '2026-10-31')['revenue'], 0)
        self.assertEqual(Line.sudo()._tnq_finance_figures('project', [self.p1.id], '2026-10-01',
                                                          '2026-10-31')['revenue'], 2200.0)
        with self.assertRaises(ValueError):
            Line._tnq_finance_figures('employee', [], '2026-10-01', '2026-10-31')

    def test_dashboard_sources(self):
        Source = self.env['tnq.dashboard.source']
        params = {'date_from': '2026-10-01', 'date_to': '2026-10-31'}
        for user in (self.u_lead, self.u_mgr, self.u_exec):
            src = Source.with_user(user)
            revenue = src.get_data_by_code('finance.revenue_by_month', params)
            self.assertEqual(revenue['type'], 'chart')
            self.assertEqual(revenue['labels'], ['2026-10'])
            gm = src.get_data_by_code('finance.gm_pct_by_project', params)
            self.assertEqual(gm['type'], 'chart')
            loss = src.get_data_by_code('finance.loss_projects', params)
            self.assertEqual(loss['type'], 'table')
            per_head = src.get_data_by_code('finance.revenue_per_head', params)
            self.assertEqual(per_head['type'], 'number')
        lead_rev = Source.with_user(self.u_lead).get_data_by_code('finance.revenue_by_month', params)
        self.assertEqual(lead_rev['datasets'][0]['data'], [3000.0])  # P1 + P2 only
        exec_rev = Source.with_user(self.u_exec).get_data_by_code('finance.revenue_by_month', params)
        self.assertEqual(exec_rev['datasets'][0]['data'], [3900.0])
        lead_gm = Source.with_user(self.u_lead).get_data_by_code('finance.gm_pct_by_project', params)
        self.assertEqual(set(lead_gm['labels']), {'P1', 'P2'})
        lead_costs = Source.with_user(self.u_lead).get_data_by_code('finance.cost_structure', params)
        self.assertNotIn('HR & recruiting', lead_costs['labels'])
        self.assertNotIn('Sales/BD', lead_costs['labels'])
        self.assertNotIn('Direct labor', lead_costs['labels'])  # guarded (P2 is a 1-person project)
        self.assertNotIn('Labor cost variance', lead_costs['labels'])
        exec_costs = Source.with_user(self.u_exec).get_data_by_code('finance.cost_structure', params)
        self.assertIn('Labor cost variance', exec_costs['labels'])
        self.assertIn('HR & recruiting', exec_costs['labels'])
        mgr_costs = Source.with_user(self.u_mgr).get_data_by_code('finance.cost_structure', params)
        self.assertNotIn('Labor cost variance', mgr_costs['labels'])
        with self.assertRaises(AccessError):
            Source.with_user(self.u_mem).get_data_by_code('finance.revenue_by_month', params)
        # department filter for an executive: per-head uses the department headcount, projects are filtered
        d1_params = dict(params, department_id=self.d1.id)
        exec_src = Source.with_user(self.u_exec)
        d1_head = exec_src.get_data_by_code('finance.revenue_per_head', d1_params)
        self.assertGreater(d1_head['value'], 0.0)
        d1_gm = exec_src.get_data_by_code('finance.gm_pct_by_project', d1_params)
        self.assertNotIn('P3', d1_gm['labels'])
        d1_rev = exec_src.get_data_by_code('finance.revenue_by_month', d1_params)
        self.assertEqual(d1_rev['datasets'][0]['data'], [3000.0])

    def test_pdf_report_viewer_aware(self):
        Report = self.env['ir.actions.report']
        html = Report.with_user(self.u_lead)._render_qweb_html('tnq_finance.action_report_pnl_monthly',
                                                                self.period.ids)[0].decode()
        self.assertIn('P1', html)
        self.assertNotIn('HR &amp; recruiting', html)
        self.assertNotIn('Labor cost variance', html)
        html = Report.with_user(self.u_exec)._render_qweb_html('tnq_finance.action_report_pnl_monthly',
                                                                self.period.ids)[0].decode()
        self.assertIn('Labor cost variance', html)
        self.period.action_reset_draft()
        with self.assertRaises(AccessError):
            Report.with_user(self.u_lead)._render_qweb_html('tnq_finance.action_report_pnl_monthly', self.period.ids)
