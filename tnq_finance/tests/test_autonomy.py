from datetime import date, timedelta

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import OptFinanceCommon


@tagged('post_install', '-at_install')
class TestAutonomyFoundations(OptFinanceCommon):

    def test_mode_inheritance(self):
        parent = self.env['hr.department'].create({'name': 'Auto parent', 'tnq_finance_mode': 'autonomous'})
        child = self.env['hr.department'].create({'name': 'Child', 'parent_id': parent.id})
        self.assertEqual(child._tnq_finance_effective_mode(), 'autonomous')
        root = self.env['hr.department'].create({'name': 'Plain root'})
        self.assertEqual(root._tnq_finance_effective_mode(), 'managed')
        child.tnq_finance_mode = 'managed'
        self.assertEqual(child._tnq_finance_effective_mode(), 'managed')

    def test_invoice_revenue_category(self):
        cat = self.env.ref('tnq_finance.revenue_cat_project')
        lines = self.lines(line_type='revenue', source='invoice')
        self.assertTrue(lines)
        self.assertTrue(all(line.revenue_category_id == cat for line in lines))

    def test_internal_purchase_is_direct(self):
        bucket = self.env.ref('tnq_finance.bucket_internal_purchase')
        args = ('project', [self.p1.id], self.MONTH, self.DAY)
        before = self.env['tnq.finance.report']._tnq_figures(*args)
        self.env['tnq.finance.manual.cost'].create({
            'month': self.MONTH, 'bucket_id': bucket.id, 'amount': 150, 'project_id': self.p1.id})
        self.recompute()
        after = self.env['tnq.finance.report']._tnq_figures(*args)
        self.assertAlmostEqual(after['gm1'], before['gm1'] - 150, places=2)
        self.assertAlmostEqual(after['direct_cost'], before['direct_cost'] + 150, places=2)


@tagged('post_install', '-at_install')
class TestCharges(OptFinanceCommon):
    """Internal charges of autonomous departments.

    Fixture reminder: D1 has 4 employees (Mgr, Lead, E1, E2 — same basis as the headcount allocation);
    Lead and E1 have the Senior grade. D1 chargeable revenue in October = P1 2200 + P2 800 = 3000.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d1.tnq_finance_mode = 'autonomous'
        cls.b_charge = cls.env.ref('tnq_finance.bucket_charge_default')

    def _charge_rule(self, **vals):
        return self.env['tnq.finance.charge.rule'].create(dict({
            'name': 'Phí', 'bucket_id': self.b_charge.id, 'basis': 'per_head', 'rate': 1000}, **vals))

    def _charge_lines(self, dept=None, period=None):
        return self.lines(period=period, source='charge', line_type='cost', department_id=dept or self.d1)

    def _fee_income(self, period=None):
        return self.lines(period=period, source='charge', line_type='revenue', department_id=False)

    def test_per_head(self):
        self._charge_rule(name='HR')
        self.recompute()
        charge = self._charge_lines()
        self.assertEqual(len(charge), 1)
        self.assertEqual(charge.amount, 4000.0)
        self.assertEqual(charge.bucket_id, self.b_charge)
        self.assertFalse(charge.project_id)
        self.assertTrue(charge.internal)
        self.assertIn('4 × 1,000', charge.label)
        self.assertTrue(charge.label.startswith('HR: '))
        fee = self._fee_income()
        self.assertEqual(fee.amount, 4000.0)
        self.assertTrue(fee.internal)
        self.assertFalse(fee.project_id)
        self.assertFalse(fee.revenue_category_id)
        self.assertEqual(fee.label, 'HR')
        # managed departments are never charged
        self.assertFalse(self._charge_lines(self.d2))
        self.assertFalse(self._charge_lines(self.d_hr))

    def test_percent_with_cap(self):
        self._charge_rule(basis='percent', rate=10, max_amount=200)
        self.recompute()
        self.assertEqual(self._charge_lines().amount, 200.0)
        self.assertEqual(self._fee_income().amount, 200.0)

    def test_percent_uncapped_label(self):
        self._charge_rule(basis='percent', rate=8)
        self.recompute()
        charge = self._charge_lines()
        self.assertEqual(charge.amount, 240.0)
        self.assertIn('8% × 3,000', charge.label)

    def test_per_level(self):
        self._charge_rule(basis='per_level', rate=0,
                          level_line_ids=[(0, 0, {'grade_id': self.senior.id, 'amount': 500})])
        self.recompute()
        # only Senior employees counted: Lead and E1
        charge = self._charge_lines()
        self.assertEqual(charge.amount, 1000.0)
        self.assertIn('Senior 2 × 500', charge.label)

    def test_fixed_spread_to_projects(self):
        self._charge_rule(basis='fixed', rate=900, spread_to_projects=True)
        self.recompute()
        lines = self.lines(source='charge', line_type='cost')
        self.assertAlmostEqual(sum(lines.mapped('amount')), 900.0, places=2)
        # billable hours: P1 40 h, P2 5 h
        self.assertEqual(lines.mapped('project_id'), self.p1 | self.p2)
        self.assertAlmostEqual(self.amount(source='charge', line_type='cost', project_id=self.p1), 800.0, places=2)
        self.assertEqual(self._fee_income().amount, 900.0)

    def test_specific_rule_wins(self):
        self._charge_rule(name='Mặt bằng', rate=1000)
        self._charge_rule(name='Mặt bằng', rate=400, department_ids=[(6, 0, self.d1.ids)])
        self.recompute()
        charge = self._charge_lines()
        self.assertEqual(len(charge), 1)
        self.assertEqual(charge.amount, 1600.0)
        rules = self.env['tnq.finance.charge.rule']._tnq_rules_for(self.company, self.d1, self.MONTH)
        self.assertEqual(rules.mapped('rate'), [400.0])

    def test_charges_per_unit_with_sub_department(self):
        Department = self.env['hr.department']
        sub = Department.create({'name': 'D1 QA', 'parent_id': self.d1.id})
        self.env['hr.employee'].create({'name': 'Tester', 'department_id': sub.id,
                                        'tnq_finance_grade_id': self.senior.id})
        infra = self._charge_rule(name='Infra', basis='fixed', rate=900)
        self._charge_rule(name='HR')
        self._charge_rule(name='Grade', basis='per_level', rate=0,
                          level_line_ids=[(0, 0, {'grade_id': self.senior.id, 'amount': 500})])
        self.recompute()
        infra_lines = self.lines(source='charge', line_type='cost', charge_rule_id=infra)
        self.assertEqual(len(infra_lines), 1)  # billed once for the unit, not per sub-department
        self.assertEqual((infra_lines.department_id, infra_lines.amount), (self.d1, 900.0))
        self.assertFalse(self._charge_lines(sub))
        # head count and grades aggregated over the unit's sub-tree
        self.assertEqual(self.amount(source='charge', line_type='cost', department_id=self.d1),
                         900.0 + 5 * 1000.0 + 3 * 500.0)
        self.assertEqual(sum(self._fee_income().mapped('amount')), 900.0 + 5000.0 + 1500.0)

    def test_charge_rule_matches_ancestors(self):
        Department = self.env['hr.department']
        parent = Department.create({'name': 'Delivery'})
        self.d1.parent_id = parent
        sub = Department.create({'name': 'D1 QA', 'parent_id': self.d1.id})
        Rule = self.env['tnq.finance.charge.rule']
        self._charge_rule(name='Mặt bằng', rate=1000)
        self._charge_rule(name='Mặt bằng', rate=300, department_ids=[(6, 0, parent.ids)])
        self._charge_rule(name='Only QA', rate=50, department_ids=[(6, 0, sub.ids)])
        rules = Rule._tnq_rules_for(self.company, self.d1, self.MONTH)
        self.assertEqual(rules.mapped('rate'), [300.0])  # rule of an ancestor beats the generic one
        specific = self._charge_rule(name='Mặt bằng', rate=400, department_ids=[(6, 0, self.d1.ids)])
        self.assertEqual(Rule._tnq_rules_for(self.company, self.d1, self.MONTH), specific)  # most specific wins
        self.recompute()
        self.assertEqual(self._charge_lines().amount, 1600.0)

    def test_rule_validity_dates(self):
        self._charge_rule(date_from=date(2026, 11, 1))
        self._charge_rule(name='Old', date_to=date(2026, 9, 30))
        self.recompute()
        self.assertFalse(self._charge_lines())

    def test_percent_negative_revenue_floor(self):
        rule = self._charge_rule(basis='percent', rate=10)
        november = date(2026, 11, 10)
        refund = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': self.partner.id, 'invoice_date': november, 'date': november,
            'invoice_line_ids': [(0, 0, {
                'name': 'credit', 'quantity': 1, 'price_unit': 500, 'tax_ids': [(6, 0, [])],
                'account_id': self.acc_income.id,
                'analytic_distribution': {str(self.p1.account_id.id): 100}})],
        })
        refund.action_post()
        period = self.env['tnq.finance.period'].create({'month': november})
        period.action_compute()
        self.assertFalse(self._charge_lines(period=period))
        self.assertFalse(self._fee_income(period=period))
        # a minimum applies even on a negative month
        rule.min_amount = 50
        period.action_compute()
        self.assertEqual(self._charge_lines(period=period).amount, 50.0)

    def test_compute_labels(self):
        rule = self._charge_rule(basis='per_head', rate=3000000)
        stats = {'revenue_by_category': {}, 'headcount': 42, 'headcount_by_grade': {}}
        self.assertEqual(rule._tnq_compute(stats), (126000000.0, '42 × 3,000,000'))
        junior = self.env['tnq.finance.grade'].create({'name': 'Junior'})
        rule.write({'basis': 'per_level', 'level_line_ids': [
            (0, 0, {'grade_id': self.senior.id, 'amount': 2000000}),
            (0, 0, {'grade_id': junior.id, 'amount': 1000000})]})
        stats['headcount_by_grade'] = {self.senior.id: 2, junior.id: 5}
        self.assertEqual(rule._tnq_compute(stats),
                         (9000000.0, 'Senior 2 × 2,000,000 + Junior 5 × 1,000,000'))
        rule.write({'basis': 'fixed', 'rate': 20})
        self.assertEqual(rule._tnq_compute(stats)[0], 20.0)
        project_cat = self.env.ref('tnq_finance.revenue_cat_project')
        internal_cat = self.env.ref('tnq_finance.revenue_cat_internal_sale')
        rule.write({'basis': 'percent', 'rate': 8})
        stats['revenue_by_category'] = {project_cat.id: 120000, internal_cat.id: 50000}
        self.assertEqual(rule._tnq_compute(stats), (9600.0, '8% × 120,000'))
        rule.category_ids = internal_cat
        self.assertEqual(rule._tnq_compute(stats)[0], 4000.0)

    def test_compute_labels_use_user_language(self):
        self.env['res.lang']._activate_lang('vi_VN')
        rule = self._charge_rule(basis='per_head', rate=3000000).with_context(lang='vi_VN')
        stats = {'revenue_by_category': {}, 'headcount': 42, 'headcount_by_grade': {}}
        self.assertEqual(rule._tnq_compute(stats)[1], '42 × 3.000.000')
        project_cat = self.env.ref('tnq_finance.revenue_cat_project')
        rule.write({'basis': 'percent', 'rate': 2.5})
        stats['revenue_by_category'] = {project_cat.id: 76000}
        self.assertEqual(rule._tnq_compute(stats)[1], '2,5% × 76.000')
        # the builder labels use the language of the computing user
        self._charge_rule(name='HR')
        self.period.with_context(lang='vi_VN').action_reset_draft()
        self.period.with_context(lang='vi_VN').action_compute()
        self.assertIn('HR: 4 × 1.000', self._charge_lines().mapped('label'))

    def test_net_unchanged(self):
        Report = self.env['tnq.finance.report']
        args = ('company', [self.company.id], self.MONTH, self.DAY)
        self.recompute()
        before = Report._tnq_figures(*args)
        net_before = self.report(self.u_exec, 'company')['entities'][0]['values']['net']
        self._charge_rule(name='HR')
        self._charge_rule(name='Nộp lại', basis='percent', rate=8)
        self._charge_rule(name='Hạ tầng', basis='fixed', rate=700)
        self.recompute()
        self.assertTrue(self._charge_lines())
        after = Report._tnq_figures(*args)
        net_after = self.report(self.u_exec, 'company')['entities'][0]['values']['net']
        self.assertAlmostEqual(after['gm2'], before['gm2'], places=2)
        self.assertAlmostEqual(net_after, net_before, places=2)

    def _office_by_department(self):
        return {d: self.amount(bucket_id=self.b_office, department_id=d) for d in (self.d1, self.d2, self.d_hr)}

    def _company_share_buckets(self):
        return self.b_office | self.b_hr | self.b_sales

    def _allocated_to_managed(self):
        result = {}
        for line in self.lines(allocated=True).filtered(lambda l: l.department_id in (self.d2 | self.d_hr)):
            key = (line.department_id.id, line.bucket_id.id, line.project_id.id)
            result[key] = round(result.get(key, 0.0) + line.amount, 2)
        return result

    def test_allocation_autonomous_weighted_like_managed(self):
        """Autonomous departments keep their weight: managed departments receive the same amounts."""
        self.d1.tnq_finance_mode = 'managed'
        self.recompute()
        baseline = self._allocated_to_managed()
        self.assertTrue(baseline)
        office_baseline = self._office_by_department()
        self.assertTrue(office_baseline[self.d1])
        self.d1.tnq_finance_mode = 'autonomous'
        self.recompute()
        self.assertEqual(self._allocated_to_managed(), baseline)
        split = self._office_by_department()
        self.assertFalse(split[self.d1])
        self.assertEqual(split[self.d2], office_baseline[self.d2])
        self.assertEqual(split[self.d_hr], office_baseline[self.d_hr])
        # headcount D1 4, D2 2, DHR 1: D1's 4/7 stays at company level
        self.assertAlmostEqual(self.amount(bucket_id=self.b_office, department_id=False, project_id=False),
                               round(500 * 4 / 7, 2), delta=0.02)
        # bench recorded on D1 itself stays in D1
        self.assertAlmostEqual(self.amount(bucket_id=self.b_bench, department_id=self.d1), 80.0, places=2)

    def test_shared_services_carries_autonomous_share(self):
        buckets = self._company_share_buckets()
        self.d1.tnq_finance_mode = 'managed'
        self.recompute()
        d1_share = sum(self.lines(department_id=self.d1).filtered(lambda l: l.bucket_id in buckets).mapped('amount'))
        company_before = sum(self.lines(line_type='cost', department_id=False, project_id=False).filtered(
            lambda l: l.bucket_id in buckets).mapped('amount'))
        self.assertTrue(d1_share)
        self.d1.tnq_finance_mode = 'autonomous'
        self.recompute()
        kept = self.lines(line_type='cost', department_id=False, project_id=False).filtered(
            lambda l: l.bucket_id in buckets)
        self.assertAlmostEqual(sum(kept.mapped('amount')), company_before + d1_share, places=2)
        self.assertFalse(any(kept.mapped('allocated')))
        share_label = self.env['tnq.finance.period'].env._(
            "share of autonomous departments, kept in Shared services")
        self.assertTrue(all(share_label in (l.label or '') for l in kept))
        report = self.report(self.u_exec, 'department')
        shared = next(e for e in report['entities'] if e['id'] == 'shared')
        company_costs = self.lines(line_type='cost', department_id=False, project_id=False).filtered(
            lambda l: l.bucket_kind != 'labor_variance')
        self.assertAlmostEqual(shared['values']['gm2'], -sum(company_costs.mapped('amount')), places=2)
        self.assertLessEqual(shared['values']['gm2'], -d1_share + 0.01)
        company = self.report(self.u_exec, 'company')['entities'][0]['values']
        self.assertAlmostEqual(report['total']['values']['net'], company['net'], places=2)

    def test_allocation_fixed_autonomous_share_stays_company(self):
        self.env['tnq.finance.allocation.rule'].create({
            'name': 'R', 'bucket_id': self.b_office.id, 'basis': 'fixed', 'project_basis': 'none',
            'line_ids': [(0, 0, {'department_id': self.d1.id, 'percentage': 70}),
                         (0, 0, {'department_id': self.d2.id, 'percentage': 30})]})
        self.recompute()
        split = self._office_by_department()
        self.assertFalse(split[self.d1])
        self.assertEqual(split[self.d2], 150.0)
        company = self.lines(bucket_id=self.b_office, department_id=False)
        self.assertAlmostEqual(sum(company.mapped('amount')), 350.0, places=2)
        self.assertFalse(any(company.mapped('allocated')))

    def test_charge_rows_separate_from_overhead(self):
        self._charge_rule(name='HR')
        self._charge_rule(name='Hạ tầng', basis='fixed', rate=700)
        self.recompute()
        self.period.action_publish()
        report = self.report(self.u_mgr, 'department')
        d1 = self.entity(report, self.d1)
        values = d1['values']
        self.assertEqual(values['charges'], 4700.0)
        self.assertEqual(sum(r['amount'] for r in d1['charge_rows']), 4700.0)
        charge_codes = {self.b_charge.code}
        self.assertFalse(charge_codes & {r['key'] for r in d1['overhead_rows']})
        # manager visibility of the default charge bucket is 'detail': one row with per-rule details
        row = next(r for r in d1['charge_rows'] if r['key'] == self.b_charge.code)
        labels = {d['label'] for d in row['details']}
        self.assertTrue(any(label.startswith('HR: ') for label in labels))
        self.assertFalse(any('(allocated)' in label for label in labels))
        bench = values['bench'] or 0.0
        self.assertAlmostEqual(values['gm1'] - values['overhead'] - bench - values['charges'], values['gm2'],
                               places=2)
        figures = self.env['tnq.finance.report']._tnq_figures('department', [self.d1.id], self.MONTH, self.DAY)
        self.assertEqual(figures['charges'], 4700.0)
        self.assertAlmostEqual(figures['gm1'] - figures['overhead'] - figures['charges'], figures['gm2'], places=2)

    def test_spread_without_hours_stays_at_department(self):
        self.env['account.analytic.line'].search([
            ('project_id', 'in', (self.p1 | self.p2).ids), ('date', '>=', self.MONTH)]).unlink()
        self._charge_rule(basis='fixed', rate=900, spread_to_projects=True)
        self.recompute()
        charge = self._charge_lines()
        self.assertEqual(len(charge), 1)
        self.assertEqual(charge.amount, 900.0)
        self.assertFalse(charge.project_id)
        self.assertFalse(charge.allocated)

    def test_journal_item_on_internal_purchase_account(self):
        bucket = self.env.ref('tnq_finance.bucket_internal_purchase')
        account = self.env['account.account'].create(
            {'code': 'OPT6500', 'name': 'Internal services', 'account_type': 'expense'})
        bucket.account_ids = account
        self.invoice(self.p1, 250, move_type='in_invoice', account=account)
        self.recompute()
        line = self.lines(bucket_id=bucket, project_id=self.p1, source='journal')
        self.assertEqual(line.amount, 250.0)
        # not routed to the default direct bucket (Travel & expenses)
        travel = self.env.ref('tnq_finance.bucket_travel')
        self.assertFalse(self.lines(bucket_id=travel, project_id=self.p1, account_id=account))


@tagged('post_install', '-at_install')
class TestRevenueEntries(OptFinanceCommon):
    """Revenue entries, cross-department timesheets and suspense items.

    D1 autonomous (manager u_mgr), D2 managed (manager u_mgr2 created here). E1 (D1, Senior: 20/h)
    logs hours on P3 (D2 project) -> internal sale D1 -> P3 of 10 h x 20 = 200 (no markup).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.d1.tnq_finance_mode = 'autonomous'
        cls.u_mgr2 = env['res.users'].create({
            'name': 'fin_mgr2', 'login': 'fin_mgr2',
            'group_ids': [(6, 0, [env.ref('tnq_base.group_manager').id, env.ref('project.group_project_user').id])]})
        cls.e_mgr2 = env['hr.employee'].create({'name': 'Mgr2', 'user_id': cls.u_mgr2.id})
        cls.d2.manager_id = cls.e_mgr2
        cls.Entry = env['tnq.finance.revenue.entry']
        cls.cat_sale = env.ref('tnq_finance.revenue_cat_internal_sale')
        cls.cat_support = env.ref('tnq_finance.revenue_cat_internal_support')
        cls.cat_other = env.ref('tnq_finance.revenue_cat_other')
        cls.b_ip = env.ref('tnq_finance.bucket_internal_purchase')

    def _log(self, hours, employee=None, project=None):
        self.env['account.analytic.line'].create({
            'name': 'cross work', 'project_id': (project or self.p3).id, 'employee_id': (employee or self.e1).id,
            'unit_amount': hours, 'date': self.DAY})

    def _cross_entries(self):
        return self.Entry.search([('origin', '=', 'timesheet'), ('month', '=', self.MONTH),
                                  ('seller_department_id', '=', self.d1.id), ('buyer_project_id', '=', self.p3.id)])

    def _cross(self, hours=10):
        self._log(hours)
        self.recompute()
        return self._cross_entries()

    def _company_net(self):
        return self.report(self.u_exec, 'company')['entities'][0]['values']['net']

    def test_cross_generates_pending(self):
        self.recompute()
        args = ('project', [self.p3.id], self.MONTH, self.DAY)
        gm1_before = self.env['tnq.finance.report']._tnq_figures(*args)['gm1']
        entry = self._cross(10)
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry.state, 'to_confirm')
        self.assertEqual(entry.category_id, self.cat_sale)
        self.assertEqual(entry.buyer_department_id, self.d2)
        self.assertEqual(entry.hours, 10.0)
        self.assertEqual(entry.amount, 200.0)
        self.assertEqual(entry.detail_ids.employee_id, self.e1)
        self.assertEqual(entry.detail_ids.amount, 200.0)
        # the buyer manager is asked to confirm
        self.assertEqual(entry.activity_ids.user_id, self.u_mgr2)
        # labor of the hours stays on the seller department, not on P3
        labor = self.lines(source='cross', department_id=self.d1, bucket_id=self.b_labor)
        self.assertEqual(labor.amount, 200.0)
        self.assertEqual(labor.hours, 10.0)
        self.assertFalse(labor.project_id)
        self.assertEqual(self.amount(bucket_id=self.b_labor, project_id=self.p3), 100.0)  # E3 only
        purchase = self.lines(bucket_id=self.b_ip, project_id=self.p3)
        self.assertEqual(purchase.amount, 200.0)
        self.assertTrue(purchase.pending)
        self.assertTrue(purchase.internal)
        self.assertEqual(purchase.entry_id, entry)
        revenue = self.lines(source='entry', line_type='revenue', department_id=self.d1)
        self.assertEqual(revenue.amount, 200.0)
        self.assertTrue(revenue.pending)
        gm1_after = self.env['tnq.finance.report']._tnq_figures(*args)['gm1']
        self.assertAlmostEqual(gm1_after, gm1_before, places=2)

    def test_markup(self):
        self.company.tnq_finance_transfer_markup = 10
        self.assertEqual(self._cross(10).amount, 220.0)
        self.d1.tnq_finance_transfer_markup = 25
        self.recompute()
        self.assertEqual(self._cross_entries().amount, 250.0)

    def test_sub_department_rolls_up_to_unit(self):
        sub = self.env['hr.department'].create({'name': 'D1 QA', 'parent_id': self.d1.id})
        tester = self.env['hr.employee'].create({'name': 'Tester', 'department_id': sub.id})  # generic 10/h
        # same unit (sub-department of D1 on a D1 project): no internal sale, labor on the project
        self._log(3, employee=tester, project=self.p1)
        self.recompute()
        self.assertFalse(self.Entry.search([('origin', '=', 'timesheet')]))
        self.assertFalse(self.lines(source='cross'))
        self.assertEqual(self.amount(bucket_id=self.b_labor, project_id=self.p1), 830.0)
        # another unit: one sale whose seller is the unit D1 (sub-department and D1 staff together)
        self._log(4, employee=tester)
        self._log(10)
        self.recompute()
        entry = self._cross_entries()
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry.seller_department_id, self.d1)
        self.assertEqual(entry.buyer_department_id, self.d2)
        self.assertEqual((entry.hours, entry.amount), (14.0, 240.0))
        self.assertEqual(entry.detail_ids.employee_id, self.e1 | tester)
        labor = self.lines(source='cross')
        self.assertEqual(labor.department_id, self.d1)
        self.assertEqual(labor.amount, 240.0)
        # the buyer purchase carries no hours (no double count of the project hours)
        self.assertFalse(self.lines(bucket_id=self.b_ip, project_id=self.p3).hours)

    def test_managed_employee_unchanged(self):
        # E3 (managed D2) working on P1 (autonomous D1): labor on the project, no internal sale
        self._log(4, employee=self.e3, project=self.p1)
        self.recompute()
        self.assertFalse(self.Entry.search([('origin', '=', 'timesheet')]))
        self.assertEqual(self.amount(bucket_id=self.b_labor, project_id=self.p1), 840.0)

    def test_confirm_moves_cost(self):
        self.recompute()
        net_before = self._company_net()
        entry = self._cross(10)
        entry.with_user(self.u_mgr2).action_confirm()
        self.assertEqual(entry.state, 'confirmed')
        self.assertEqual(entry.confirmed_by_id, self.u_mgr2)
        self.assertFalse(entry.activity_ids)
        self.recompute()
        revenue = self.lines(source='entry', line_type='revenue', department_id=self.d1)
        self.assertEqual(revenue.amount, 200.0)
        self.assertEqual(revenue.revenue_category_id, self.cat_sale)
        self.assertTrue(revenue.internal)
        self.assertFalse(revenue.pending)
        purchase = self.lines(bucket_id=self.b_ip, project_id=self.p3)
        self.assertEqual(purchase.amount, 200.0)
        self.assertFalse(purchase.pending)
        self.assertTrue(purchase.internal)
        self.assertAlmostEqual(self._company_net(), net_before, places=2)

    def test_recompute_keeps_confirmed(self):
        entry = self._cross(10)
        entry.with_user(self.u_exec).action_confirm()
        self._log(5)
        self.recompute()
        entries = self._cross_entries()
        self.assertEqual(len(entries), 2)
        confirmed = entries.filtered(lambda e: e.state == 'confirmed')
        self.assertEqual(confirmed, entry)
        self.assertEqual((confirmed.hours, confirmed.amount), (10.0, 200.0))
        pending = entries - confirmed
        self.assertEqual(pending.state, 'to_confirm')
        self.assertEqual((pending.hours, pending.amount), (5.0, 100.0))
        self.assertEqual(pending.detail_ids.hours, 5.0)
        # recomputing again neither duplicates nor changes; pending hours follow the timesheets
        self.recompute()
        self.assertEqual(self._cross_entries(), entries)
        self._log(2)
        self.recompute()
        self.assertEqual(self._cross_entries(), entries)
        self.assertEqual((pending.hours, pending.amount), (7.0, 140.0))
        self.assertEqual((confirmed.hours, confirmed.amount), (10.0, 200.0))
        self.assertEqual(self.amount(bucket_id=self.b_ip, project_id=self.p3, pending=False), 200.0)
        self.assertEqual(self.amount(bucket_id=self.b_ip, project_id=self.p3, pending=True), 140.0)
        # timesheets removed: the pending entry disappears, the confirmed one stays
        self.env['account.analytic.line'].search([('name', '=', 'cross work'), ('unit_amount', 'in', (5, 2))]).unlink()
        self.recompute()
        self.assertEqual(self._cross_entries(), confirmed)

    def test_seller_cannot_confirm(self):
        entry = self._cross(10)
        with self.assertRaises((AccessError, UserError)):
            entry.with_user(self.u_mgr).action_confirm()
        self.assertEqual(entry.state, 'to_confirm')
        # a manual internal entry submitted by the seller manager: still not self-confirmable
        manual = self.Entry.with_user(self.u_mgr).create({
            'name': 'QA support', 'month': self.DAY, 'category_id': self.cat_support.id,
            'seller_department_id': self.d1.id, 'buyer_department_id': self.d2.id, 'amount': 300})
        self.assertEqual(manual.month, self.MONTH)
        manual.action_submit()
        self.assertEqual(manual.state, 'to_confirm')
        with self.assertRaises((AccessError, UserError)):
            manual.action_confirm()
        # seller managers cannot force the state either
        with self.assertRaises(AccessError):
            manual.write({'state': 'confirmed'})
        # the same person managing the buyer department too may confirm
        self.d2.manager_id = self.e_mgr
        entry.with_user(self.u_mgr).action_confirm()
        self.assertEqual(entry.state, 'confirmed')

    def _period(self, month, publish=False):
        period = self.env['tnq.finance.period'].create({'month': month})
        period.action_compute()
        if publish:
            period.action_publish()
        return period

    def test_published_month_carries_entry(self):
        nov = date(2026, 11, 1)
        entry = self._cross(10)
        self.period.action_publish()
        entry.with_user(self.u_mgr2).action_confirm()
        # recorded in the first open month, the published figures are untouched
        self.assertEqual(entry.state, 'confirmed')
        self.assertEqual(entry.month, nov)
        self.assertEqual(entry.carried_from_month, self.MONTH)
        self.assertTrue(any('2026-10' in m.body and '2026-11' in m.body for m in entry.message_ids))
        self.assertTrue(self.lines(bucket_id=self.b_ip, project_id=self.p3).pending)
        # recomputing October never re-creates the carried amount
        self.recompute()
        self.assertFalse(self._cross_entries())
        self.assertFalse(self.lines(entry_id=entry))
        self.assertFalse(self.lines(bucket_id=self.b_ip, project_id=self.p3))
        self.assertEqual(self.amount(source='cross', department_id=self.d1, bucket_id=self.b_labor), 200.0)
        self.assertEqual(self.Entry.search([('origin', '=', 'timesheet')]), entry)
        # November counts the confirmed entry once; its sync leaves the carried entry alone
        period_nov = self._period(nov)
        self.assertEqual(self.Entry.search([('origin', '=', 'timesheet')]), entry)
        self.assertEqual((entry.month, entry.state, entry.amount), (nov, 'confirmed', 200.0))
        purchase = self.lines(period=period_nov, bucket_id=self.b_ip, project_id=self.p3)
        self.assertEqual(purchase.amount, 200.0)
        self.assertFalse(purchase.pending)
        revenue = self.lines(period=period_nov, entry_id=entry, line_type='revenue')
        self.assertEqual(revenue.amount, 200.0)
        self.assertFalse(revenue.pending)
        self.assertEqual(revenue.department_id, self.d1)
        period_nov.action_reset_draft()
        period_nov.action_compute()
        self.assertEqual(self.amount(period=period_nov, entry_id=entry, line_type='revenue'), 200.0)

    def test_carried_rejected_entry_write_off(self):
        nov, dec = date(2026, 11, 1), date(2026, 12, 1)
        entry = self._cross(10)
        self.period.action_publish()
        entry.with_user(self.u_mgr2).action_reject('Not ours')
        self.assertEqual((entry.state, entry.month, entry.carried_from_month), ('rejected', nov, self.MONTH))
        # a carried suspense item still holds its hours: recomputing October creates no duplicate
        self.recompute()
        self.assertFalse(self._cross_entries())
        self.period.action_publish()
        # November published as well: the next resolution lands in December, original month kept
        self._period(nov, publish=True)
        entry.with_user(self.u_exec).action_write_off()
        self.assertEqual((entry.state, entry.month, entry.carried_from_month), ('written_off', dec, self.MONTH))
        self.recompute()
        self.assertFalse(self._cross_entries())

    def test_submit_carries_draft_of_published_month(self):
        self.period.action_publish()
        manual = self.Entry.with_user(self.u_mgr).create({
            'name': 'Late support', 'month': self.MONTH, 'category_id': self.cat_support.id,
            'seller_department_id': self.d1.id, 'buyer_department_id': self.d2.id, 'amount': 300})
        with self.assertRaises(AccessError):
            manual.with_user(self.u_mgr).write({'carried_from_month': self.MONTH})
        manual.with_user(self.u_mgr).action_submit()
        self.assertEqual((manual.state, manual.month, manual.carried_from_month),
                         ('to_confirm', date(2026, 11, 1), self.MONTH))
        # an entry of an open month is never carried
        open_entry = self.Entry.create({
            'name': 'Open month', 'month': date(2026, 11, 1), 'category_id': self.cat_support.id,
            'seller_department_id': self.d1.id, 'buyer_department_id': self.d2.id, 'amount': 10})
        open_entry.action_submit()
        open_entry.with_user(self.u_mgr2).action_confirm()
        self.assertEqual((open_entry.month, open_entry.carried_from_month), (date(2026, 11, 1), False))

    def test_adjusted_entry_hours_change_noted(self):
        entry = self._cross(10)
        entry.with_user(self.u_exec).action_adjust(150)
        self._log(5)
        self.recompute()
        self.assertEqual((entry.hours, entry.amount), (15.0, 150.0))
        notes = [m.body for m in entry.message_ids if 'Hours changed' in (m.body or '')]
        self.assertEqual(len(notes), 1)
        self.assertIn('15', notes[0])
        self.assertIn('150', notes[0])
        self.recompute()  # nothing changed: no new note
        self.assertEqual(len([m for m in entry.message_ids if 'Hours changed' in (m.body or '')]), 1)

    def test_detail_amount_hidden_from_buyer(self):
        entry = self._cross(10)
        detail = entry.detail_ids.with_user(self.u_mgr2)
        self.assertEqual(detail.read(['hours'])[0]['hours'], 10.0)
        with self.assertRaises(AccessError):
            detail.read(['amount'])
        self.assertEqual(entry.with_user(self.u_mgr2).read(['amount'])[0]['amount'], 200.0)
        self.assertEqual(entry.detail_ids.with_user(self.u_exec).read(['amount'])[0]['amount'], 200.0)

    def test_reject_and_resolve(self):
        entry = self._cross(10)
        with self.assertRaises(UserError):
            entry.with_user(self.u_mgr2).action_reject()
        with self.assertRaises(AccessError):
            entry.with_user(self.u_mgr).write({'reject_reason': 'seller cannot'})
        entry.with_user(self.u_mgr2).write({'reject_reason': 'Not our project'})
        entry.with_user(self.u_mgr2).action_reject()
        self.assertEqual(entry.state, 'rejected')
        self.assertEqual(entry.reject_reason, 'Not our project')
        self.recompute()
        self.assertTrue(self.lines(pending=True))
        with self.assertRaises(AccessError):
            entry.with_user(self.u_mgr2).action_write_off()
        with self.assertRaises(AccessError):
            entry.with_user(self.u_mgr).action_write_off()
        entry.with_user(self.u_exec).action_write_off()
        self.assertEqual(entry.state, 'written_off')
        self.recompute()
        self.assertFalse(self.lines(pending=True))
        self.assertFalse(self.lines(entry_id=entry))
        self.assertEqual(self._cross_entries(), entry)
        self.assertEqual(self.amount(source='cross', department_id=self.d1, bucket_id=self.b_labor), 200.0)

    def test_adjust_and_assign(self):
        entry = self._cross(10)
        entry.with_user(self.u_mgr2).action_reject('Too expensive')
        with self.assertRaises(AccessError):
            entry.with_user(self.u_mgr2).action_adjust(150)
        entry.with_user(self.u_exec).action_adjust(150)
        self.assertEqual((entry.state, entry.amount), ('to_confirm', 150.0))
        self.recompute()
        self.assertEqual(entry.amount, 150.0)  # an adjusted amount survives recomputation
        entry.with_user(self.u_mgr2).action_reject('Still no')
        entry.with_user(self.u_exec).action_assign_to_buyer()
        self.assertEqual(entry.state, 'confirmed')
        self.recompute()
        self.assertEqual(self._cross_entries(), entry)  # no remainder for the same hours
        self.assertEqual(self.amount(bucket_id=self.b_ip, project_id=self.p3, pending=False), 150.0)

    def test_other_category_needs_executive(self):
        self.env['tnq.finance.charge.rule'].create({
            'name': 'Nộp lại', 'bucket_id': self.env.ref('tnq_finance.bucket_charge_default').id,
            'basis': 'percent', 'rate': 10})
        entry = self.Entry.with_user(self.u_mgr).create({
            'name': 'Cash workshop', 'month': self.MONTH, 'category_id': self.cat_other.id,
            'seller_department_id': self.d1.id, 'amount': 500})
        self.assertEqual(entry.state, 'draft')
        entry.action_submit()
        self.assertTrue(entry.activity_ids.user_id.has_group('tnq_base.group_executive'))
        with self.assertRaises((AccessError, UserError)):
            entry.action_confirm()
        entry.with_user(self.u_exec).action_confirm()
        self.recompute()
        revenue = self.lines(source='entry', line_type='revenue', department_id=self.d1)
        self.assertEqual(revenue.amount, 500.0)
        self.assertFalse(revenue.internal)
        self.assertFalse(revenue.pending)
        self.assertEqual(revenue.revenue_category_id, self.cat_other)
        self.assertEqual(len(self.lines(entry_id=entry)), 1)
        # percent charge sees the confirmed ad-hoc revenue: 10% x (3000 + 500)
        self.assertEqual(self.amount(source='charge', line_type='cost', department_id=self.d1), 350.0)

    def test_internal_requires_buyer(self):
        with self.assertRaises(ValidationError):
            self.Entry.create({'name': 'X', 'month': self.MONTH, 'category_id': self.cat_support.id,
                               'seller_department_id': self.d1.id, 'amount': 10})
        entry = self.Entry.create({'name': 'Y', 'month': self.MONTH, 'category_id': self.cat_support.id,
                                   'seller_department_id': self.d1.id, 'buyer_kind': 'company', 'amount': 80})
        entry.action_submit()
        with self.assertRaises((AccessError, UserError)):
            entry.with_user(self.u_mgr).action_confirm()
        entry.with_user(self.u_exec).action_confirm()
        self.recompute()
        purchase = self.lines(entry_id=entry, line_type='cost')
        self.assertEqual(purchase.amount, 80.0)
        self.assertFalse(purchase.project_id or purchase.department_id)

    def test_access_scope(self):
        entry = self.Entry.create({'name': 'Ad-hoc', 'month': self.MONTH, 'category_id': self.cat_other.id,
                                   'seller_department_id': self.d1.id, 'amount': 50})
        cross = self._cross(10)
        self.assertEqual(self.Entry.with_user(self.u_mgr).search([]), entry | cross)
        self.assertEqual(self.Entry.with_user(self.u_mgr2).search([]), cross)
        self.assertTrue(cross.detail_ids.with_user(self.u_mgr2).read(['hours']))
        with self.assertRaises(AccessError):
            entry.with_user(self.u_mgr2).read(['amount'])
        for user in (self.u_lead, self.u_mem):
            with self.assertRaises(AccessError):
                self.Entry.with_user(user).search([])
        # a manager cannot create entries for a department he does not manage
        with self.assertRaises(AccessError):
            self.Entry.with_user(self.u_mgr2).create({
                'name': 'Z', 'month': self.MONTH, 'category_id': self.cat_other.id,
                'seller_department_id': self.d1.id, 'amount': 5})
        # nor for his own managed (non-autonomous) department
        with self.assertRaises(AccessError):
            self.Entry.with_user(self.u_mgr2).create({
                'name': 'Z', 'month': self.MONTH, 'category_id': self.cat_other.id,
                'seller_department_id': self.d2.id, 'amount': 5})

    def test_publish_warns_pending(self):
        entry = self._cross(10)
        computed_on = self.period.computed_on
        self.period.action_publish()
        self.assertEqual(self.period.computed_on, computed_on)  # snapshot up to date: not recomputed
        self.assertEqual(self.period.state, 'published')
        self.assertIn(entry.name, self.period.warning_note)
        self.assertIn(entry.name, self.period.message_ids[0].body)

    def test_publish_recomputes_stale_snapshot(self):
        entry = self._cross(10)
        entry.with_user(self.u_mgr2).action_confirm()
        # the snapshot was computed in an earlier transaction, before the confirmation
        self.period.computed_on = entry.write_date - timedelta(minutes=5)
        self.period.action_publish()
        self.assertEqual(self.period.state, 'published')
        self.assertGreater(self.period.computed_on, entry.write_date)
        purchase = self.lines(bucket_id=self.b_ip, project_id=self.p3)
        self.assertEqual(purchase.amount, 200.0)
        self.assertFalse(purchase.pending)
        self.assertNotIn(entry.name, self.period.warning_note or '')


class AutonomyReportCommon(OptFinanceCommon):
    """Viewer-aware reporting: D1 autonomous (manager u_mgr), D2 managed (manager u_mgr2).

    Charges on D1: HR 4 heads x 1,000 = 4,000 and Hạ tầng fixed 700 -> 4,700 (fee income at company level).
    Confirmed internal support D1 -> D2: 300 (revenue of D1, internal purchase of D2).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.d1.tnq_finance_mode = 'autonomous'
        cls.u_mgr2 = env['res.users'].create({
            'name': 'fin_mgr2', 'login': 'fin_mgr2',
            'group_ids': [(6, 0, [env.ref('tnq_base.group_manager').id, env.ref('project.group_project_user').id])]})
        cls.e_mgr2 = env['hr.employee'].create({'name': 'Mgr2', 'user_id': cls.u_mgr2.id})
        cls.d2.manager_id = cls.e_mgr2
        cls.b_charge = env.ref('tnq_finance.bucket_charge_default')
        cls.b_ip = env.ref('tnq_finance.bucket_internal_purchase')
        cls.cat_project = env.ref('tnq_finance.revenue_cat_project')
        cls.cat_support = env.ref('tnq_finance.revenue_cat_internal_support')
        Rule = env['tnq.finance.charge.rule']
        Rule.create({'name': 'HR', 'bucket_id': cls.b_charge.id, 'basis': 'per_head', 'rate': 1000})
        Rule.create({'name': 'Hạ tầng', 'bucket_id': cls.b_charge.id, 'basis': 'fixed', 'rate': 700})
        cls.Entry = env['tnq.finance.revenue.entry']
        cls.sale = cls.Entry.create({
            'name': 'QA support', 'month': cls.MONTH, 'category_id': cls.cat_support.id,
            'seller_department_id': cls.d1.id, 'buyer_department_id': cls.d2.id, 'amount': 300})
        cls.sale.action_submit()
        cls.sale.with_user(cls.u_exec).action_confirm()
        cls.period.action_reset_draft()
        cls.period.action_compute()
        cls.period.action_publish()

    def _figures(self, user, scope, ids):
        return self.env['tnq.finance.pnl.line'].with_user(user)._tnq_finance_figures(
            scope, ids, self.MONTH, self.MONTH.replace(day=31))



@tagged('post_install', '-at_install')
class TestAutonomyReport(AutonomyReportCommon):

    def test_department_total_note(self):
        report = self.report(self.u_exec, 'department')
        self.assertIn('internal', report['total_note'])
        self.assertFalse(self.report(self.u_exec, 'project').get('total_note'))
        self.assertFalse(self.report(self.u_mgr, 'department').get('total_note'))

    def test_manager_managed_sees_nothing(self):
        self.assertEqual(self.d2._tnq_finance_effective_mode(), 'managed')
        self.assertFalse(self.report(self.u_mgr2, 'department')['entities'])
        self.assertFalse(self.report(self.u_mgr2, 'project')['entities'])
        figures = self._figures(self.u_mgr2, 'department', [self.d2.id])
        self.assertEqual((figures['revenue'], figures['gm1'], figures['gm2']), (0.0, 0.0, 0.0))
        self.assertFalse(self._figures(self.u_mgr2, 'project', [self.p3.id])['revenue'])
        # a leader of a project of a managed department does not see it either
        self.p3.user_id = self.u_lead
        self.assertEqual({e['id'] for e in self.report(self.u_lead)['entities']}, {self.p1.id, self.p2.id})
        # dashboards: nothing for the managed manager
        Source = self.env['tnq.dashboard.source'].with_user(self.u_mgr2)
        params = {'date_from': '2026-10-01', 'date_to': '2026-10-31'}
        self.assertEqual(Source.get_data_by_code('finance.revenue_by_month', params)['datasets'][0]['data'], [0.0])
        self.assertFalse(Source.get_data_by_code('finance.gm_pct_by_project', params)['labels'])
        # the executive still sees D2
        self.assertIn(self.d2.id, {e['id'] for e in self.report(self.u_exec, 'department')['entities']})

    def test_autonomous_manager_sees_charges_and_categories(self):
        d1 = self.entity(self.report(self.u_mgr, 'department'), self.d1)
        values = d1['values']
        self.assertEqual(values['charges'], 4700.0)
        labels = {r['label']: r['amount'] for r in values['charge_rule_rows']}
        self.assertEqual(len(labels), 2)
        self.assertEqual(labels[next(k for k in labels if k.startswith('HR: '))], 4000.0)
        self.assertEqual(labels[next(k for k in labels if k.startswith('Hạ tầng'))], 700.0)
        categories = {r['label']: r['amount'] for r in values['revenue_by_category']}
        self.assertEqual(categories[self.cat_support.name], 300.0)
        self.assertEqual(categories[self.cat_project.name], 3000.0)
        self.assertEqual(values['revenue'], 3300.0)
        self.assertEqual(values['unit_result'], values['gm2'])
        bench = values['bench'] or 0.0
        self.assertAlmostEqual(values['gm1'] - values['overhead'] - bench - values['charges'], values['gm2'],
                               places=2)
        self.assertEqual((values['pending_in'], values['pending_out']), (0.0, 0.0))
        figures = self._figures(self.u_mgr, 'department', [self.d1.id])
        self.assertEqual(figures['internal_revenue'], 300.0)
        self.assertEqual(figures['charges'], 4700.0)
        self.assertAlmostEqual(figures['unit_result'], figures['gm2'], places=2)
        self.assertAlmostEqual(figures['gm2'], values['gm2'], places=2)
        # leaders see the charges total only (default leader visibility 'amount'): one row, no rule detail
        self.b_charge.leader_visibility = 'amount'
        rows = self.env['tnq.finance.report'].with_user(self.u_lead)._tnq_present(
            self.env['tnq.finance.report']._tnq_aggregate('department', self.env['tnq.finance.report']._tnq_fetch(
                [('period_id', '=', self.period.id), ('department_id', '=', self.d1.id)]))[self.d1.id],
            'leader')['values']['charge_rule_rows']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['amount'], 4700.0)

    def test_company_eliminates_internal(self):
        company = self.report(self.u_exec, 'company')['entities'][0]['values']
        external = self.lines(line_type='revenue', internal=False, pending=False)
        self.assertTrue(self.lines(line_type='revenue', internal=True))
        self.assertEqual(company['revenue'], round(sum(external.mapped('amount')), 2))
        self.assertEqual(company['revenue'], 3900.0)
        self.assertEqual(company['charges'], 0.0)
        figures = self._figures(self.u_exec, 'company', [self.company.id])
        self.assertEqual(figures['revenue'], 3900.0)
        self.assertEqual(figures['internal_revenue'], 0.0)
        self.assertEqual(figures['charges'], 0.0)
        self.assertAlmostEqual(figures['gm2'], company['gm2'], places=2)
        # internal purchase of D2 eliminated too: company GM1 = external revenue - external direct costs
        direct = self.lines(line_type='cost', internal=False, pending=False).filtered(
            lambda l: l.bucket_kind in ('direct_labor', 'direct_other', 'internal_purchase'))
        self.assertAlmostEqual(company['gm1'], 3900.0 - sum(direct.mapped('amount')), places=2)

    def test_shared_services_entity(self):
        report = self.report(self.u_exec, 'department')
        shared = next(e for e in report['entities'] if e['id'] == 'shared')
        self.assertEqual(shared['name'], self.env['tnq.finance.report'].env._("Shared services"))
        fee = self.lines(source='charge', line_type='revenue', department_id=False)
        self.assertEqual(shared['values']['revenue'], 4700.0)
        self.assertEqual(shared['values']['revenue'], sum(fee.mapped('amount')))
        company_costs = self.lines(line_type='cost', department_id=False, project_id=False).filtered(
            lambda l: l.bucket_kind != 'labor_variance')
        self.assertAlmostEqual(shared['values']['gm2'], 4700.0 - sum(company_costs.mapped('amount')), places=2)
        self.assertFalse(shared['values']['labor_variance'])
        # not visible to managers
        self.assertNotIn('shared', {e['id'] for e in self.report(self.u_mgr, 'department')['entities']})
        # D2 carries the internal purchase in its direct costs
        d2 = self.entity(report, self.d2)
        self.assertIn(self.b_ip.code, {r['key'] for r in d2['direct_rows']})
        # company net unchanged by the internal flows: departments total = company figures
        company = self.report(self.u_exec, 'company')['entities'][0]['values']
        self.assertAlmostEqual(report['total']['values']['net'], company['net'], places=2)
        # executive drill-down on the shared entity
        action = self.env['tnq.finance.report'].with_user(self.u_exec).action_open_entity_lines(
            'department', 'shared', str(self.MONTH))
        self.assertIn(('project_id', '=', False), action['domain'])

    def test_pending_not_counted(self):
        Report = self.env['tnq.finance.report'].with_user(self.u_exec)
        before = {e['id']: e['values'] for e in Report.get_pnl_report('department', str(self.MONTH))['entities']}
        self.period.action_reset_draft()
        pending = self.Entry.create({
            'name': 'Disputed support', 'month': self.MONTH, 'category_id': self.cat_support.id,
            'seller_department_id': self.d1.id, 'buyer_department_id': self.d2.id, 'amount': 500})
        pending.action_submit()
        self.period.action_compute()
        self.assertTrue(self.lines(entry_id=pending, pending=True))
        after = {e['id']: e['values'] for e in Report.get_pnl_report('department', str(self.MONTH))['entities']}
        self.assertEqual(after[self.d1.id]['pending_in'], 500.0)
        self.assertEqual(after[self.d2.id]['pending_out'], 500.0)
        for dept in (self.d1, self.d2):
            self.assertAlmostEqual(after[dept.id]['gm2'], before[dept.id]['gm2'], places=2)
            self.assertAlmostEqual(after[dept.id]['revenue'], before[dept.id]['revenue'], places=2)
        figures = self._figures(self.u_exec, 'department', [self.d1.id])
        self.assertAlmostEqual(figures['gm2'], before[self.d1.id]['gm2'], places=2)


@tagged('post_install', '-at_install')
class TestAutonomyUi(AutonomyReportCommon):
    """Dashboard sources, report payload used by the OWL / PDF views, entry wizards and filters."""

    SOURCES = ('finance.revenue_by_category', 'finance.charges_by_item', 'finance.unit_result_by_month',
               'finance.pending_items')
    PARAMS = {'date_from': '2026-10-01', 'date_to': '2026-10-31'}

    def _pending(self, amount=500):
        """A submitted (unconfirmed) internal support D1 -> D2, in an open month."""
        self.period.action_reset_draft()
        entry = self.Entry.create({
            'name': 'Disputed support', 'month': self.MONTH, 'category_id': self.cat_support.id,
            'seller_department_id': self.d1.id, 'buyer_department_id': self.d2.id, 'amount': amount})
        entry.action_submit()
        return entry

    def _data(self, user, code):
        return self.env['tnq.dashboard.source'].with_user(user).get_data_by_code(code, dict(self.PARAMS))

    def test_sources_payload_types(self):
        Source = self.env['tnq.dashboard.source']
        for code in self.SOURCES:
            source = Source.search([('code', '=', code)])
            self.assertEqual(source.category, 'Finance', code)
            self.assertEqual(source.source_type, 'method', code)
            for user in (self.u_mgr, self.u_exec):
                self.assertEqual(self._data(user, code)['type'], source.payload_type, (code, user.login))

    def test_revenue_by_category_source(self):
        data = self._data(self.u_mgr, 'finance.revenue_by_category')
        self.assertEqual(data['chart'], 'doughnut')
        values = dict(zip(data['labels'], data['datasets'][0]['data']))
        self.assertEqual(values[self.cat_project.name], 3000.0)
        self.assertEqual(values[self.cat_support.name], 300.0)
        # the managed manager sees nothing
        self.assertFalse(self._data(self.u_mgr2, 'finance.revenue_by_category')['labels'])

    def test_charges_by_item_source(self):
        data = self._data(self.u_mgr, 'finance.charges_by_item')
        self.assertEqual(data['chart'], 'hbar')
        self.assertEqual(dict(zip(data['labels'], data['datasets'][0]['data'])), {'HR': 4000.0, 'Hạ tầng': 700.0})
        # company scope eliminates the charges
        self.assertFalse(self._data(self.u_exec, 'finance.charges_by_item')['labels'])
        self.assertFalse(self._data(self.u_mgr2, 'finance.charges_by_item')['labels'])

    def test_unit_result_by_month_source(self):
        data = self._data(self.u_mgr, 'finance.unit_result_by_month')
        self.assertEqual(data['chart'], 'bar')
        self.assertEqual(len(data['datasets']), 3)
        revenue, charges, result = (d['data'][-1] for d in data['datasets'])
        d1 = self.entity(self.report(self.u_mgr, 'department'), self.d1)['values']
        self.assertEqual((revenue, charges), (3300.0, 4700.0))
        self.assertAlmostEqual(result, d1['unit_result'], places=2)

    def test_pending_items_source(self):
        entry = self._pending()
        for user in (self.u_mgr2, self.u_mgr, self.u_exec):
            data = self._data(user, 'finance.pending_items')
            self.assertEqual(data['res_model'], 'tnq.finance.revenue.entry')
            row = next(r for r in data['rows'] if r['id'] == entry.id)
            self.assertEqual((row['seller'], row['buyer'], row['amount']), ('D1', 'D2', 500.0))
            self.assertIn('days_pending', row)
            self.assertEqual({c['key'] for c in data['columns']},
                             {'name', 'seller', 'buyer', 'amount', 'days_pending'})
        entry.with_user(self.u_mgr2).action_confirm()
        self.assertFalse(self._data(self.u_mgr2, 'finance.pending_items')['rows'])

    def test_awaiting_me_filter(self):
        entry = self._pending()
        Entry = self.env['tnq.finance.revenue.entry']
        self.assertIn(entry, Entry.with_user(self.u_mgr2).search([('tnq_awaiting_me', '=', True)]))
        self.assertNotIn(entry, Entry.with_user(self.u_mgr).search([('tnq_awaiting_me', '=', True)]))
        self.assertIn(entry, Entry.with_user(self.u_mgr).search([]))  # still visible to the seller
        adhoc = Entry.create({'name': 'Cash sale', 'month': self.MONTH,
                              'category_id': self.env.ref('tnq_finance.revenue_cat_other').id,
                              'seller_department_id': self.d1.id, 'amount': 50})
        adhoc.action_submit()
        mine = Entry.with_user(self.u_exec).search([('tnq_awaiting_me', '=', True)])
        self.assertIn(adhoc, mine)
        self.assertNotIn(adhoc, Entry.with_user(self.u_mgr2).search([('tnq_awaiting_me', '=', True)]))
        self.assertTrue(entry.with_user(self.u_mgr2).tnq_awaiting_me)
        # a buyer department without manager: the executive gets the activity, hence the entry
        orphan = Entry.create({'name': 'Support HR', 'month': self.MONTH, 'category_id': self.cat_support.id,
                               'seller_department_id': self.d1.id, 'buyer_department_id': self.d_hr.id,
                               'amount': 70})
        orphan.action_submit()
        self.assertIn(orphan, Entry.with_user(self.u_exec).search([('tnq_awaiting_me', '=', True)]))
        self.assertTrue(orphan.with_user(self.u_exec).tnq_awaiting_me)
        self.assertNotIn(entry, Entry.with_user(self.u_exec).search([('tnq_awaiting_me', '=', True)]))

    def test_reject_and_adjust_wizards(self):
        entry = self._pending()
        Wizard = self.env['tnq.finance.revenue.entry.wizard']
        wizard = Wizard.with_user(self.u_mgr2).create({'entry_id': entry.id, 'mode': 'reject', 'reason': ' '})
        with self.assertRaises(UserError):
            wizard.action_apply()
        wizard.reason = 'Not ordered'
        wizard.action_apply()
        self.assertEqual((entry.state, entry.reject_reason), ('rejected', 'Not ordered'))
        with self.assertRaises(AccessError):
            Wizard.with_user(self.u_mgr2).create({'entry_id': entry.id, 'mode': 'adjust', 'amount': 1}).action_apply()
        Wizard.with_user(self.u_exec).create({'entry_id': entry.id, 'mode': 'adjust', 'amount': 250}).action_apply()
        self.assertEqual((entry.state, entry.amount, entry.adjusted), ('to_confirm', 250.0, True))

    def test_entity_autonomous_flag(self):
        report = self.report(self.u_exec, 'department')
        self.assertTrue(self.entity(report, self.d1)['autonomous'])
        self.assertFalse(self.entity(report, self.d2)['autonomous'])
        self.assertFalse(next(e for e in report['entities'] if e['id'] == 'shared')['autonomous'])
        self.assertFalse(report['total']['autonomous'])  # mixed view: plain GM2 layout
        self.assertTrue(self.report(self.u_mgr, 'department')['total']['autonomous'])  # only D1
        projects = self.report(self.u_exec, 'project')
        self.assertTrue(self.entity(projects, self.p1)['autonomous'])
        self.assertFalse(self.entity(projects, self.p3)['autonomous'])

    def test_no_delivery_unit_drilldown_excludes_shared(self):
        action = self.env['tnq.finance.report'].with_user(self.u_exec).action_open_entity_lines(
            'department', 0, str(self.MONTH))
        lines = self.env['tnq.finance.pnl.line'].search(action['domain'])
        self.assertTrue(lines)
        self.assertFalse(lines.filtered(lambda l: l.source == 'charge'))
        self.assertFalse(lines.filtered(lambda l: l.line_type == 'cost' and l.bucket_kind != 'labor_variance'
                                        and not l.project_id))
        report = self.report(self.u_exec, 'department')
        unassigned = next(e for e in report['entities'] if e['id'] == 0)
        self.assertAlmostEqual(sum(lines.filtered(lambda l: l.line_type == 'revenue').mapped('amount')),
                               unassigned['values']['revenue'], places=2)

    def test_charge_rule_rows_keyed_by_rule_in_total(self):
        d3 = self.env['hr.department'].create({'name': 'D3', 'tnq_finance_mode': 'autonomous'})
        self.env['hr.employee'].create({'name': 'E D3', 'department_id': d3.id})
        self.recompute()
        report = self.report(self.u_exec, 'department')
        d1_labels = {r['label'] for r in self.entity(report, self.d1)['values']['charge_rule_rows']}
        self.assertTrue(any(label.startswith('HR: ') for label in d1_labels))
        total = {r['label']: r['amount'] for r in report['total']['values']['charge_rule_rows']}
        self.assertEqual(total, {'HR': 5000.0, 'Hạ tầng': 1400.0})

    def test_hidden_charge_bucket_has_no_fallback_row(self):
        self.b_charge.manager_visibility = 'hidden'
        values = self.entity(self.report(self.u_mgr, 'department'), self.d1)['values']
        self.assertEqual(values['charge_rule_rows'], [])
        self.assertTrue(values['has_hidden'])
        self.assertEqual(values['charges'], 4700.0)
        self.assertFalse(self.entity(self.report(self.u_mgr, 'department'), self.d1)['charge_rows'])

    def test_cost_structure_includes_charges(self):
        data = self._data(self.u_mgr, 'finance.cost_structure')
        values = dict(zip(data['labels'], data['datasets'][0]['data']))
        label = self.env['tnq.finance.report'].env._("Internal charges")
        self.assertEqual(values[label], 4700.0)
        self.b_charge.manager_visibility = 'hidden'
        data = self._data(self.u_mgr, 'finance.cost_structure')
        self.assertNotIn(label, data['labels'])

    def test_pdf_autonomous_blocks(self):
        Report = self.env['ir.actions.report']
        html = Report.with_user(self.u_mgr)._render_qweb_html('tnq_finance.action_report_pnl_monthly',
                                                               self.period.ids)[0].decode()
        self.assertIn('Revenue by category', html)
        self.assertIn('HR: 4 × 1,000', html)
        self.assertIn('Unit result', html)
        html = Report.with_user(self.u_exec)._render_qweb_html('tnq_finance.action_report_pnl_monthly',
                                                                self.period.ids)[0].decode()
        self.assertIn('Shared services', html)

    def test_pdf_charges_shown_without_autonomous_flag(self):
        """Charge rows follow the same rule as the OWL report: shown whenever the entity has charges."""
        report = self.report(self.u_exec, 'department')
        self.assertFalse(report['total']['autonomous'])
        self.assertEqual({r['label'] for r in report['total']['values']['charge_rule_rows']}, {'HR', 'Hạ tầng'})
        html = self.env['ir.actions.report'].with_user(self.u_exec)._render_qweb_html(
            'tnq_finance.action_report_pnl_monthly', self.period.ids)[0].decode()
        self.assertRegex(html, r'>\s*HR\s*<')  # total row: one row per rule name
