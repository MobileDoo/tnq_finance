from odoo import fields, models


class ProjectProject(models.Model):
    _inherit = 'project.project'

    tnq_finance_sale_rate = fields.Float(
        string='Hourly sale rate', groups='tnq_base.group_executive',
        help="Used for accrued (unbilled) T&M revenue. Empty: the company default rate is used.")
