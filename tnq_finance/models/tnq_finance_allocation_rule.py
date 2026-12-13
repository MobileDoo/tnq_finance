from odoo import api, fields, models
from odoo.exceptions import ValidationError

BASIS = [
    ('headcount', 'Headcount'),
    ('hours', 'Billable hours'),
    ('revenue', 'Revenue'),
    ('fixed', 'Fixed percentage'),
]
PROJECT_BASIS = [
    ('hours', 'Billable hours'),
    ('revenue', 'Revenue'),
    ('headcount', 'People on the project'),
    ('none', 'Keep at department level'),
]


class OptFinanceAllocationRule(models.Model):
    """How a company-level cost bucket is spread: company -> departments -> projects.

    Step 1 (company -> departments) uses ``basis`` restricted to ``department_ids`` (all
    departments with a non-zero basis when empty); ``fixed`` uses the percentage lines.
    Step 2 (department -> projects of that delivery unit) uses ``project_basis``.
    Buckets without a rule use headcount then billable hours.
    """
    _name = 'tnq.finance.allocation.rule'
    _description = 'Cost allocation rule'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    bucket_id = fields.Many2one('tnq.finance.cost.bucket', required=True,
                                domain="[('kind', 'in', ('overhead', 'bench', 'direct_other'))]")
    basis = fields.Selection(BASIS, required=True, default='headcount', string='Company → departments basis')
    department_ids = fields.Many2many('hr.department', string='Target departments',
                                      help="Empty: every department with a non-zero basis.")
    line_ids = fields.One2many('tnq.finance.allocation.rule.line', 'rule_id', string='Fixed percentages')
    project_basis = fields.Selection(PROJECT_BASIS, required=True, default='hours',
                                     string='Department → projects basis')

    @api.constrains('basis', 'line_ids')
    def _check_fixed(self):
        for rule in self:
            if rule.basis == 'fixed':
                total = sum(rule.line_ids.mapped('percentage'))
                if abs(total - 100.0) > 0.01:
                    raise ValidationError(self.env._("Fixed percentages must add up to 100%% (now %s%%).", round(total, 2)))

    @api.model
    def _tnq_rule_for(self, bucket, company):
        return self.sudo().search([('bucket_id', '=', bucket.id), ('company_id', '=', company.id)], limit=1)


class OptFinanceAllocationRuleLine(models.Model):
    _name = 'tnq.finance.allocation.rule.line'
    _description = 'Cost allocation fixed share'

    rule_id = fields.Many2one('tnq.finance.allocation.rule', required=True, ondelete='cascade')
    department_id = fields.Many2one('hr.department', required=True)
    percentage = fields.Float(required=True)
