from odoo import api, fields, models


class OptFinanceRevenueCategory(models.Model):
    """Category of a revenue line (projects, internal support, internal sale, ad-hoc)."""
    _name = 'tnq.finance.revenue.category'
    _description = 'Finance revenue category'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Char()
    sequence = fields.Integer(default=10)
    kind = fields.Selection([
        ('project', 'From projects'),
        ('internal_support', 'Internal support'),
        ('internal_sale', 'Sale to another unit'),
        ('other', 'Outside projects / ad-hoc'),
    ], required=True, default='other')
    internal = fields.Boolean(compute='_compute_internal', store=True, readonly=False,
                              help="Internal revenue: one side of an internal pair, eliminated at company scope.")
    chargeable = fields.Boolean(compute='_compute_chargeable', store=True, readonly=False,
                                help="Counted by the percentage internal charges.")
    company_id = fields.Many2one('res.company', help="Empty: shared by all companies.")

    @api.model
    def _tnq_by_kind(self, kind):
        """Default category of a kind: the module record, else the first category of that kind."""
        category = self.env.ref(f'tnq_finance.revenue_cat_{kind}', raise_if_not_found=False)
        if category and category.kind == kind:
            return category
        return self.sudo().search([('kind', '=', kind)], limit=1)

    @api.depends('kind')
    def _compute_internal(self):
        for cat in self:
            cat.internal = cat.kind in ('internal_support', 'internal_sale')

    @api.depends('kind')
    def _compute_chargeable(self):
        for cat in self:
            cat.chargeable = cat.kind in ('project', 'other')
