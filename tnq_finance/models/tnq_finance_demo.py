"""Demo data loader (called from demo/tnq_finance_demo.xml only)."""
import logging

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class OptFinancePeriodDemo(models.Model):
    _inherit = 'tnq.finance.period'

    @api.model
    def _tnq_finance_load_demo(self):
        env = self.sudo().env
        company = env.company
        if env['tnq.finance.period'].search_count([('company_id', '=', company.id)]):
            return
        if not env['account.journal'].search([('type', '=', 'sale'), ('company_id', '=', company.id)], limit=1):
            try:
                env['account.chart.template'].try_loading('generic_coa', company, install_demo=False)
            except Exception:  # noqa: BLE001 - demo only: keep the install working without accounting
                _logger.warning("tnq_finance demo: no chart of accounts, invoices and bills are skipped")
        ref = env.ref
        company.tnq_finance_bench_mode = 'timesheet'  # other modules' demo employees have no capacity plan
        Department = env['hr.department']
        du1 = Department.create({'name': 'Delivery Unit 1', 'tnq_finance_delivery': True})
        du2 = Department.create({'name': 'Delivery Unit 2', 'tnq_finance_delivery': True})
        back = Department.create({'name': 'Back office'})
        Grade = env['tnq.finance.grade']
        junior, middle, senior = Grade.create([{'name': 'Junior', 'sequence': 1}, {'name': 'Middle', 'sequence': 2},
                                               {'name': 'Senior', 'sequence': 3}])
        dev = env['hr.job'].create({'name': 'Software Developer (finance demo)'})
        Rate = env['tnq.finance.cost.rate']
        start = fields.Date.today().replace(month=1, day=1) - relativedelta(years=1)
        Rate.create([
            {'grade_id': junior.id, 'hourly_cost': 10.0, 'loaded_factor': 1.3, 'date_from': start},
            {'grade_id': middle.id, 'hourly_cost': 16.0, 'loaded_factor': 1.3, 'date_from': start},
            {'grade_id': senior.id, 'hourly_cost': 25.0, 'loaded_factor': 1.3, 'date_from': start},
            {'job_id': dev.id, 'grade_id': senior.id, 'hourly_cost': 28.0, 'loaded_factor': 1.3, 'date_from': start},
            {'hourly_cost': 14.0, 'loaded_factor': 1.0, 'date_from': start},
        ])
        Employee = env['hr.employee']
        demo_user = ref('base.user_demo', raise_if_not_found=False)
        if demo_user:
            demo_user.write({'group_ids': [(4, ref('tnq_base.group_leader').id)]})
        manager = Employee.create({'name': 'Linh (DU1 manager)', 'department_id': du1.id,
                                   'tnq_finance_grade_id': senior.id, 'job_id': dev.id})
        du1.manager_id = manager
        lead_vals = {'department_id': du1.id, 'parent_id': manager.id, 'tnq_finance_grade_id': senior.id}
        lead = Employee.search([('user_id', '=', demo_user.id), ('company_id', '=', company.id)], limit=1) \
            if demo_user else Employee
        if lead:  # the demo user already has an employee (hr demo data): make it the Alpha lead
            lead.write(lead_vals)
        else:
            lead = Employee.create(dict(lead_vals, name='Minh (Alpha lead)',
                                        user_id=demo_user.id if demo_user else False))
        people_du1 = [manager, lead] + [Employee.create({
            'name': name, 'department_id': du1.id, 'parent_id': lead.id, 'tnq_finance_grade_id': grade.id})
            for name, grade in [('An', middle), ('Binh', junior), ('Chi', middle)]]
        people_du2 = [Employee.create({'name': name, 'department_id': du2.id, 'tnq_finance_grade_id': grade.id})
                      for name, grade in [('Dung', senior), ('Giang', middle), ('Hoa', junior)]]
        Employee.create([{'name': 'Khanh (HR)', 'department_id': back.id},
                         {'name': 'Lan (Accounting)', 'department_id': back.id}])
        Project = env['project.project']
        alpha = Project.create({'name': 'Alpha - Logistics platform', 'department_id': du1.id, 'engagement_type': 'tm',
                                'user_id': demo_user.id if demo_user else False, 'tnq_finance_sale_rate': 45.0})
        beta = Project.create({'name': 'Beta - Banking portal', 'department_id': du1.id, 'engagement_type': 'fixed'})
        gamma = Project.create({'name': 'Gamma - ODC retail', 'department_id': du2.id, 'engagement_type': 'odc'})
        internal = Project.create({'name': 'Internal R&D', 'department_id': du1.id, 'engagement_type': 'internal'})
        env['tnq.finance.allocation.rule'].create([
            {'name': 'Office by headcount', 'bucket_id': ref('tnq_finance.bucket_office').id, 'basis': 'headcount',
             'department_ids': [(6, 0, (du1 | du2).ids)], 'project_basis': 'hours'},
            {'name': 'Sales/BD by revenue', 'bucket_id': ref('tnq_finance.bucket_sales').id, 'basis': 'revenue',
             'project_basis': 'revenue'},
            {'name': 'Management fixed split', 'bucket_id': ref('tnq_finance.bucket_management').id, 'basis': 'fixed',
             'line_ids': [(0, 0, {'department_id': du1.id, 'percentage': 60.0}),
                          (0, 0, {'department_id': du2.id, 'percentage': 40.0})], 'project_basis': 'revenue'},
        ])
        AAL = env['account.analytic.line']
        partner = env['res.partner'].create({'name': 'Demo Customer Ltd (finance)'})
        vendor = env['res.partner'].create({'name': 'Demo Subcontractor JSC (finance)'})
        income = env['account.account'].search([('account_type', '=', 'income'),
                                                *env['account.account']._check_company_domain(company)], limit=1)
        expense = env['account.account'].search([('account_type', '=', 'expense'),
                                                 *env['account.account']._check_company_domain(company)], limit=1)
        if expense:
            ref('tnq_finance.bucket_subcontractors').account_ids = [(4, expense.id)]
        today = fields.Date.today().replace(day=1)
        for offset, factor in ((2, 1.0), (1, 1.1)):
            month = today - relativedelta(months=offset)
            day = month + relativedelta(days=9)
            plan = [(alpha, people_du1[1:4], 120), (beta, people_du1[3:], 100), (gamma, people_du2, 150),
                    (internal, people_du1[:1], 40), (beta, people_du1[:1], 40)]
            for project, people, hours in plan:
                for emp in people:
                    AAL.create({'name': 'Demo work', 'project_id': project.id, 'employee_id': emp.id,
                                'unit_amount': round(hours * factor), 'date': day})
            if income:
                for project, amount, move_type in ((alpha, 16000, 'out_invoice'), (beta, 14000, 'out_invoice'),
                                                   (gamma, 15500, 'out_invoice'), (beta, 1000, 'out_refund')):
                    move = env['account.move'].create({
                        'move_type': move_type, 'partner_id': partner.id, 'invoice_date': day, 'date': day,
                        'invoice_line_ids': [(0, 0, {
                            'name': 'Services %s' % month.strftime('%m/%Y'), 'quantity': 1,
                            'price_unit': amount * factor, 'account_id': income.id, 'tax_ids': [(6, 0, [])],
                            'analytic_distribution': {str(project.account_id.id): 100}})],
                    })
                    move.action_post()
            if expense:
                bill = env['account.move'].create({
                    'move_type': 'in_invoice', 'partner_id': vendor.id, 'invoice_date': day, 'date': day,
                    'invoice_line_ids': [(0, 0, {
                        'name': 'Subcontracted QA', 'quantity': 1, 'price_unit': 3000 * factor,
                        'account_id': expense.id, 'tax_ids': [(6, 0, [])],
                        'analytic_distribution': {str(beta.account_id.id): 100}})],
                })
                bill.action_post()
            payroll = env['tnq.finance.manual.cost'].create({
                'month': month, 'bucket_id': ref('tnq_finance.bucket_labor_variance').id, 'amount': 26000 * factor,
                'note': 'Delivery payroll (real, from payroll software)'})
            env['tnq.finance.manual.cost'].create([
                {'month': month, 'bucket_id': ref('tnq_finance.bucket_office').id, 'amount': 4000,
                 'note': 'Office rent'},
                {'month': month, 'bucket_id': ref('tnq_finance.bucket_hr').id, 'amount': 3500,
                 'note': 'HR team and recruiting'},
                {'month': month, 'bucket_id': ref('tnq_finance.bucket_management').id, 'amount': 6000,
                 'note': 'Management'},
                {'month': month, 'bucket_id': ref('tnq_finance.bucket_sales').id, 'amount': 2500,
                 'note': 'Business development'},
                {'month': month, 'bucket_id': ref('tnq_finance.bucket_it').id, 'amount': 1200,
                 'note': 'Internal IT and tools'},
            ])
            period = self.create({'month': month, 'company_id': company.id})
            period.action_compute()
            # Demo: real payroll = standard labor + 6% (other modules' demo timesheets also carry standard cost)
            standard = sum(period.line_ids.filtered(
                lambda l: l.bucket_kind in ('direct_labor', 'bench')).mapped('amount'))
            payroll.amount = round(standard * 1.06, -2)
            period.action_compute()
            period.action_publish()
