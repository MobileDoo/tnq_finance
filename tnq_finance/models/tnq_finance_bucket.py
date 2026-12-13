from odoo import api, fields, models
from odoo.exceptions import ValidationError

VISIBILITY = [
    ('detail', 'Detail (rows and sources)'),
    ('amount', 'Amount only (one row)'),
    ('lump', 'Lumped into "Other operating costs"'),
    ('hidden', 'Hidden (counted in totals, not shown)'),
]
# from most open to most restrictive
VISIBILITY_RANK = {'detail': 0, 'amount': 1, 'lump': 2, 'hidden': 3}

KINDS = [
    ('direct_labor', 'Direct labor (standard rate)'),
    ('direct_other', 'Other direct cost'),
    ('overhead', 'Operating overhead'),
    ('bench', 'Bench'),
    ('labor_variance', 'Labor cost variance'),
    ('internal_charge', 'Internal charge'),
    ('internal_purchase', 'Internal purchase'),
]


def stricter(*values):
    """Most restrictive of the given visibility values."""
    values = [v for v in values if v]
    return max(values, key=VISIBILITY_RANK.get) if values else 'hidden'


class OptFinanceCostBucket(models.Model):
    """A group of costs (gray zone) and how much of it each access level sees.

    Executives always see the detail. Leaders and managers see the bucket according to
    ``leader_visibility`` / ``manager_visibility``:

    * ``detail``: one row per bucket plus its sources (accounts, manual entries);
    * ``amount``: one row with the bucket total;
    * ``lump``: merged into the "Other operating costs" row;
    * ``hidden``: not shown at all, but still counted in the overhead total and in GM2
      so that the margin stays truthful.

    Direct costs (labor, other direct) can only be ``detail`` or ``amount``, because merging
    them into overhead would change GM1. The labor cost variance (real payroll - standard
    labor) is always executive-only.
    """
    _name = 'tnq.finance.cost.bucket'
    _description = 'Finance cost bucket'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    kind = fields.Selection(KINDS, required=True, default='overhead')
    is_default = fields.Boolean(
        string='Default for its kind',
        help="Overhead: receives expenses that match no bucket and the lumped amounts (\"Other operating costs\").\n"
             "Other direct cost: receives project-tagged expenses whose account matches no direct bucket.")
    company_id = fields.Many2one('res.company', help="Empty: shared by all companies.")
    account_ids = fields.Many2many(
        'account.account', string='Accounts',
        help="Posted journal items on these accounts feed the bucket. For the labor cost variance bucket, "
             "these are the real payroll accounts.")
    analytic_account_ids = fields.Many2many(
        'account.analytic.account', string='Analytic accounts',
        help="Posted journal items distributed to these analytic accounts feed the bucket "
             "(project analytic accounts always take precedence).")
    allow_manual = fields.Boolean(string='Manual costs', default=True,
                                  help="Monthly amounts can be entered manually (costs outside Odoo).")
    leader_visibility = fields.Selection(VISIBILITY, required=True, default='lump')
    manager_visibility = fields.Selection(VISIBILITY, required=True, default='amount')
    note = fields.Text(translate=True)

    _code_company_uniq = models.Constraint('UNIQUE(code, company_id)', 'The bucket code must be unique per company.')

    @api.constrains('kind', 'leader_visibility', 'manager_visibility')
    def _check_visibility(self):
        for bucket in self:
            levels = (bucket.leader_visibility, bucket.manager_visibility)
            if bucket.kind in ('direct_labor', 'direct_other', 'internal_purchase') and any(v in ('lump', 'hidden') for v in levels):
                raise ValidationError(self.env._(
                    "Direct cost buckets can only be shown in detail or as an amount: merging them into "
                    "overhead would change the gross margin (GM1)."))
            if bucket.kind == 'labor_variance' and any(v != 'hidden' for v in levels):
                raise ValidationError(self.env._("The labor cost variance is executive-only: it must stay hidden."))

    @api.onchange('kind')
    def _onchange_kind(self):
        if self.kind == 'labor_variance':
            self.leader_visibility = self.manager_visibility = 'hidden'
        elif self.kind in ('direct_labor', 'direct_other', 'internal_purchase'):
            self.leader_visibility = self.manager_visibility = 'detail'
        elif self.kind == 'internal_charge':
            self.leader_visibility, self.manager_visibility = 'amount', 'detail'

    def _visibility_for(self, level):
        """Visibility of this bucket for an access level ('executive'|'manager'|'leader')."""
        self.ensure_one()
        if level == 'executive':
            return 'detail'
        if self.kind == 'labor_variance':
            return 'hidden'
        if level == 'manager':
            return self.manager_visibility
        if level == 'leader':
            return self.leader_visibility
        return 'hidden'

    @api.model
    def _tnq_buckets_for(self, company, active_only=True):
        return self.sudo().with_context(active_test=active_only).search(
            [('company_id', 'in', [company.id, False])])
