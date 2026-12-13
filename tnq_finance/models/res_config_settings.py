from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    tnq_finance_accrual = fields.Boolean(related='company_id.tnq_finance_accrual', readonly=False)
    tnq_finance_sale_rate = fields.Monetary(related='company_id.tnq_finance_sale_rate', readonly=False,
                                            currency_field='currency_id')
    tnq_finance_transfer_markup = fields.Float(related='company_id.tnq_finance_transfer_markup', readonly=False)
    tnq_finance_min_team_size = fields.Integer(related='company_id.tnq_finance_min_team_size', readonly=False)
    tnq_finance_confirm_days = fields.Integer(related='company_id.tnq_finance_confirm_days', readonly=False)
    tnq_finance_bench_mode = fields.Selection(related='company_id.tnq_finance_bench_mode', readonly=False)
