from datetime import date

from odoo.tests import TransactionCase


class OptFinanceCommon(TransactionCase):
    """Small company: 3 departments, 4 projects, timesheets, invoices, bills, manual costs.

    October 2026 figures (bench basis = timesheets):
      P1 (D1, T&M, PM = leader): revenue 2000 + 50% of 400 = 2200; labor 300 + 400 + 100 = 800 (40 h, 3 people)
      P2 (D1, fixed, PM = leader): revenue 1000 - 200 = 800; labor 100 (5 h, 1 person); subcontractor 300
      P3 (D2): revenue 50% of 400 = 200 + 600 = 800; labor 100 (10 h, 1 person)
      PI (D1, internal): 8 h of e2 -> bench 80 for D1
      Unassigned revenue (no project analytic): 100
      Overhead: office bill 500 (company), HR manual 300 (company), management manual 120 (D2),
                sales manual 90 (company)
      Real payroll: manual 2000 + payroll account entry 100 -> variance 2100 - 1080 = 1020
    """
    MONTH = date(2026, 10, 1)
    DAY = date(2026, 10, 15)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        if not env['account.journal'].search([('type', '=', 'sale'), ('company_id', '=', cls.company.id)], limit=1):
            env['account.chart.template'].try_loading('generic_coa', cls.company, install_demo=False)
        cls.company.write({'tnq_finance_bench_mode': 'timesheet', 'tnq_finance_min_team_size': 3,
                           'tnq_finance_accrual': False})
        Account = env['account.account']
        company_domain = Account._check_company_domain(cls.company)
        cls.acc_income = Account.search([('account_type', '=', 'income'), *company_domain], limit=1)
        cls.acc_expense = Account.create({'code': 'OPT6010', 'name': 'Subcontracting', 'account_type': 'expense'})
        cls.acc_office = Account.create({'code': 'OPT6100', 'name': 'Office rent', 'account_type': 'expense'})
        cls.acc_payroll = Account.create({'code': 'OPT6400', 'name': 'Salaries', 'account_type': 'expense'})
        cls.acc_liability = Account.search([('account_type', '=', 'liability_current'), *company_domain], limit=1)
        ref = env.ref
        cls.b_labor = ref('tnq_finance.bucket_direct_labor')
        cls.b_sub = ref('tnq_finance.bucket_subcontractors')
        cls.b_office = ref('tnq_finance.bucket_office')
        cls.b_hr = ref('tnq_finance.bucket_hr')
        cls.b_mgmt = ref('tnq_finance.bucket_management')
        cls.b_sales = ref('tnq_finance.bucket_sales')
        cls.b_other = ref('tnq_finance.bucket_other')
        cls.b_bench = ref('tnq_finance.bucket_bench')
        cls.b_variance = ref('tnq_finance.bucket_labor_variance')
        cls.b_sub.account_ids = cls.acc_expense
        cls.b_office.account_ids = cls.acc_office
        cls.b_variance.account_ids = cls.acc_payroll

        def user(login, group):
            return env['res.users'].create({
                'name': login, 'login': login,
                'group_ids': [(6, 0, [ref(group).id, ref('project.group_project_user').id])]})

        cls.u_exec = user('fin_exec', 'tnq_base.group_executive')
        cls.u_mgr = user('fin_mgr', 'tnq_base.group_manager')
        cls.u_lead = user('fin_lead', 'tnq_base.group_leader')
        cls.u_mem = user('fin_mem', 'tnq_base.group_member')

        Grade = env['tnq.finance.grade']
        cls.senior = Grade.create({'name': 'Senior'})
        cls.job_dev = env['hr.job'].create({'name': 'Developer (finance test)'})
        Rate = env['tnq.finance.cost.rate']
        Rate.create([
            {'hourly_cost': 10.0, 'date_from': date(2026, 1, 1)},                       # generic
            {'grade_id': cls.senior.id, 'hourly_cost': 20.0, 'date_from': date(2026, 1, 1)},
            {'grade_id': cls.senior.id, 'job_id': cls.job_dev.id, 'hourly_cost': 25.0, 'loaded_factor': 1.2,
             'date_from': date(2026, 1, 1)},                                              # 30 / h
            {'grade_id': cls.senior.id, 'hourly_cost': 99.0, 'date_from': date(2025, 1, 1),
             'date_to': date(2025, 12, 31)},                                              # expired
        ])
        Employee = env['hr.employee']
        Department = env['hr.department']
        cls.e_mgr = Employee.create({'name': 'Mgr', 'user_id': cls.u_mgr.id})
        cls.d1 = Department.create({'name': 'D1', 'manager_id': cls.e_mgr.id})
        cls.d2 = Department.create({'name': 'D2'})
        cls.d_hr = Department.create({'name': 'DHR'})
        cls.e_mgr.department_id = cls.d1
        cls.e_lead = Employee.create({'name': 'Lead', 'user_id': cls.u_lead.id, 'department_id': cls.d1.id,
                                      'job_id': cls.job_dev.id, 'tnq_finance_grade_id': cls.senior.id,
                                      'parent_id': cls.e_mgr.id})
        cls.e1 = Employee.create({'name': 'E1', 'department_id': cls.d1.id, 'tnq_finance_grade_id': cls.senior.id,
                                  'parent_id': cls.e_lead.id})
        cls.e2 = Employee.create({'name': 'E2', 'department_id': cls.d1.id, 'parent_id': cls.e_lead.id})
        cls.e3 = Employee.create({'name': 'E3', 'department_id': cls.d2.id})
        cls.e_hr = Employee.create({'name': 'HR person', 'department_id': cls.d_hr.id})
        cls.e_mem = Employee.create({'name': 'Mem', 'user_id': cls.u_mem.id, 'department_id': cls.d2.id})

        Project = env['project.project']
        cls.p1 = Project.create({'name': 'P1', 'department_id': cls.d1.id, 'engagement_type': 'tm',
                                 'user_id': cls.u_lead.id})
        cls.p2 = Project.create({'name': 'P2', 'department_id': cls.d1.id, 'engagement_type': 'fixed',
                                 'user_id': cls.u_lead.id})
        cls.p3 = Project.create({'name': 'P3', 'department_id': cls.d2.id, 'engagement_type': 'tm'})
        cls.pi = Project.create({'name': 'PI', 'department_id': cls.d1.id, 'engagement_type': 'internal'})

        AAL = env['account.analytic.line']
        for project, emp, hours in [(cls.p1, cls.e_lead, 10), (cls.p1, cls.e1, 20), (cls.p1, cls.e2, 10),
                                    (cls.p2, cls.e1, 5), (cls.p3, cls.e3, 10), (cls.pi, cls.e2, 8)]:
            AAL.create({'name': 'work', 'project_id': project.id, 'employee_id': emp.id, 'unit_amount': hours,
                        'date': cls.DAY})
        # a timesheet of another month must be ignored
        AAL.create({'name': 'work', 'project_id': cls.p1.id, 'employee_id': cls.e1.id, 'unit_amount': 50,
                    'date': date(2026, 9, 10)})

        cls.partner = env['res.partner'].create({'name': 'Customer'})
        cls.invoice(cls.p1, 2000)
        cls.invoice(cls.p2, 1000)
        cls.invoice(cls.p2, 200, move_type='out_refund')
        cls.invoice(cls.p3, 600)
        cls.invoice(False, 400, distribution={str(cls.p1.account_id.id): 50, str(cls.p3.account_id.id): 50})
        cls.invoice(False, 100)
        cls.invoice(cls.p1, 5000, post=False)  # draft: ignored
        cls.invoice(cls.p2, 300, move_type='in_invoice', account=cls.acc_expense)
        cls.invoice(False, 500, move_type='in_invoice', account=cls.acc_office)
        entry = env['account.move'].create({
            'move_type': 'entry', 'date': cls.DAY,
            'line_ids': [(0, 0, {'name': 'Salaries', 'account_id': cls.acc_payroll.id, 'debit': 100.0}),
                         (0, 0, {'name': 'Salaries', 'account_id': cls.acc_liability.id, 'credit': 100.0})],
        })
        entry.action_post()
        Manual = env['tnq.finance.manual.cost']
        Manual.create([
            {'month': cls.DAY, 'bucket_id': cls.b_variance.id, 'amount': 2000, 'note': 'Real payroll'},
            {'month': cls.MONTH, 'bucket_id': cls.b_hr.id, 'amount': 300, 'note': 'Recruiting'},
            {'month': cls.MONTH, 'bucket_id': cls.b_mgmt.id, 'amount': 120, 'department_id': cls.d2.id,
             'note': 'D2 management'},
            {'month': cls.MONTH, 'bucket_id': cls.b_sales.id, 'amount': 90, 'note': 'Pre-sales'},
        ])
        cls.period = env['tnq.finance.period'].create({'month': cls.DAY})
        cls.period.action_compute()

    @classmethod
    def invoice(cls, project, amount, move_type='out_invoice', account=None, distribution=None, post=True):
        if distribution is None:
            distribution = {str(project.account_id.id): 100} if project else False
        move = cls.env['account.move'].create({
            'move_type': move_type, 'partner_id': cls.partner.id, 'invoice_date': cls.DAY, 'date': cls.DAY,
            'invoice_line_ids': [(0, 0, {
                'name': 'line', 'quantity': 1, 'price_unit': amount, 'tax_ids': [(6, 0, [])],
                'account_id': (account or cls.acc_income).id, 'analytic_distribution': distribution})],
        })
        if post:
            move.action_post()
        return move

    # helpers ---------------------------------------------------------------
    def lines(self, period=None, **filters):
        domain = [('period_id', '=', (period or self.period).id)]
        domain += [(k, '=', v.id if hasattr(v, 'id') else v) for k, v in filters.items()]
        return self.env['tnq.finance.pnl.line'].search(domain)

    def amount(self, **filters):
        return round(sum(self.lines(**filters).mapped('amount')), 2)

    def recompute(self):
        self.period.action_reset_draft()
        self.period.action_compute()

    def report(self, user, scope='project', month=None):
        return self.env['tnq.finance.report'].with_user(user).get_pnl_report(scope, month or str(self.MONTH))

    def entity(self, report, record):
        return next(e for e in report['entities'] if e['id'] == record.id)
