from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    tnq_finance_accrual = fields.Boolean(
        string='Accrue unbilled T&M revenue',
        help="Add accrued revenue for billable hours of Time & Material / ODC projects that are not invoiced yet "
             "(hours x hourly sale rate).")
    tnq_finance_sale_rate = fields.Monetary(
        string='Default hourly sale rate', currency_field='currency_id',
        help="Used for accrued revenue when the project has no own hourly sale rate.")
    tnq_finance_transfer_markup = fields.Float(
        string='Transfer markup (%)', default=0.0,
        help="Default markup on internal sales between units.")
    tnq_finance_min_team_size = fields.Integer(
        string='Minimum team size for labor detail', default=3,
        help="Leaders and managers do not see direct labor detail (labor and other direct costs are merged, "
             "hours hidden) for projects or departments with fewer people than this, so that nobody can infer "
             "the cost of an individual.")
    tnq_finance_confirm_days = fields.Integer(
        string='Confirmation deadline (days)', default=5,
        help="Days the buyer has to confirm or reject a revenue entry. After that the entry is escalated to an "
             "executive; rejected entries go to an executive at once.")
    tnq_finance_bench_mode = fields.Selection([
        ('capacity', 'Capacity minus billable hours'),
        ('timesheet', 'Non-billable timesheets only'),
    ], string='Bench cost basis', default='capacity', required=True,
        help="Capacity: for delivery staff, (working-calendar hours - billable hours) x standard rate.\n"
             "Timesheet: only hours logged on internal / non-billable projects x standard rate.")
