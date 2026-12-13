from odoo import fields, models


class HrDepartment(models.Model):
    _inherit = 'hr.department'

    tnq_finance_delivery = fields.Boolean(
        string='Delivery unit (bench)',
        help="Employees of this department (and its sub-departments) are delivery staff: their unbilled capacity "
             "is counted as bench cost when the bench basis is 'Capacity minus billable hours'.")
    tnq_finance_mode = fields.Selection([
        ('managed', 'Managed by the company'), ('autonomous', 'Autonomous'),
    ], string='Finance mode', help="Empty: inherit from the parent department (root default: managed).")
    tnq_finance_transfer_markup = fields.Float(
        string='Transfer markup (%)',
        help="Markup on internal sales between units. Empty or 0: company value.")

    def _tnq_finance_effective_mode(self):
        self.ensure_one()
        dept = self
        while dept:
            if dept.tnq_finance_mode:
                return dept.tnq_finance_mode
            dept = dept.parent_id
        return 'managed'


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    tnq_finance_grade_id = fields.Many2one(
        'tnq.finance.grade', string='Cost grade', groups='tnq_base.group_executive,hr.group_hr_user',
        help="Grade used to pick the standard hourly cost rate (with the job position).")
