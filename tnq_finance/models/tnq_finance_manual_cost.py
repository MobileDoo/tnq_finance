from odoo import api, fields, models
from odoo.exceptions import ValidationError


class OptFinanceManualCost(models.Model):
    """Monthly cost that is not recorded in Odoo accounting (CE has no payroll).

    Typical use: the real payroll total of delivery staff (bucket "Labor cost variance"),
    overhead staff payroll (HR, Management buckets), bonuses, insurance, rent paid elsewhere.
    Without department/project the amount is allocated by the bucket's allocation rule.
    """
    _name = 'tnq.finance.manual.cost'
    _description = 'Manual monthly cost'
    _inherit = ['mail.thread']
    _order = 'month desc, bucket_id, id'

    month = fields.Date(required=True, default=lambda self: fields.Date.context_today(self).replace(day=1),
                        tracking=True, help="Any day of the month; stored as the first day.")
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    bucket_id = fields.Many2one('tnq.finance.cost.bucket', required=True, tracking=True,
                                domain="[('allow_manual', '=', True), ('kind', 'in', ('direct_other', 'internal_purchase', 'overhead', 'labor_variance'))]")
    bucket_kind = fields.Selection(related='bucket_id.kind')
    department_id = fields.Many2one('hr.department', tracking=True)
    project_id = fields.Many2one('project.project', tracking=True)
    amount = fields.Monetary(required=True, currency_field='currency_id', tracking=True)
    note = fields.Char()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('month'):
                vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('month'):
            vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().write(vals)

    @api.constrains('bucket_id', 'project_id', 'department_id')
    def _check_bucket(self):
        for cost in self:
            if cost.bucket_id.kind in ('direct_labor', 'bench'):
                raise ValidationError(self.env._(
                    "Direct labor and bench are computed from timesheets at standard rates; enter real payroll "
                    "in the labor cost variance bucket instead."))
            if cost.bucket_id.kind == 'labor_variance' and (cost.project_id or cost.department_id):
                raise ValidationError(self.env._("Real payroll is company-level: leave department and project empty."))
