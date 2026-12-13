import calendar

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain
from odoo.tools.misc import formatLang

CHARGE_BASIS = [
    ('percent', '% of revenue'),
    ('per_head', 'Per head'),
    ('per_level', 'Per cost grade'),
    ('fixed', 'Fixed amount'),
]


def _fmt(env, value):
    """Number for charge labels in the language of ``env`` (3,000,000 / 3.000.000, 2.5 / 2,5)."""
    value = round(value or 0.0, 2)
    digits = 0 if value == round(value) else 1 if value == round(value, 1) else 2
    return formatLang(env, value, digits=digits)


class OptFinanceChargeRule(models.Model):
    """Internal charge paid each month by autonomous departments to the company (Shared services).

    One cost line per (autonomous unit, rule) in the unit P&L (bucket of kind ``internal_charge``)
    and the counterpart company-level fee income; both are internal and eliminated at company scope.
    """
    _name = 'tnq.finance.charge.rule'
    _description = 'Internal charge rule'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True, tracking=True,
                       help="Label of the charge line. Rules naming a department explicitly override generic "
                            "rules with the same name.")
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    bucket_id = fields.Many2one('tnq.finance.cost.bucket', required=True, tracking=True,
                                domain="[('kind', '=', 'internal_charge')]")
    department_ids = fields.Many2many(
        'hr.department', string='Departments',
        help="Empty: every autonomous unit. A rule naming a department applies to the autonomous units at or "
             "below it; among rules with the same name the most specific one wins.")
    basis = fields.Selection(CHARGE_BASIS, required=True, default='per_head', tracking=True)
    rate = fields.Float(tracking=True,
                        help="Percentage for '% of revenue', amount per person for 'Per head', monthly amount "
                             "for 'Fixed amount'.")
    level_line_ids = fields.One2many('tnq.finance.charge.rule.level', 'rule_id', string='Amounts per grade')
    category_ids = fields.Many2many('tnq.finance.revenue.category', string='Revenue categories',
                                    help="Revenue base of '% of revenue'. Empty: chargeable categories.")
    min_amount = fields.Monetary(string='Monthly minimum', currency_field='currency_id', help="0: none.")
    max_amount = fields.Monetary(string='Monthly maximum', currency_field='currency_id', help="0: none.")
    date_from = fields.Date(string='Valid from')
    date_to = fields.Date(string='Valid to')
    spread_to_projects = fields.Boolean(
        help="Spread the charge to the department's projects by billable hours (default: keep it at "
             "department level).")

    @api.constrains('min_amount', 'max_amount', 'date_from', 'date_to')
    def _check_bounds(self):
        for rule in self:
            if rule.min_amount < 0 or rule.max_amount < 0:
                raise ValidationError(self.env._("Minimum and maximum amounts cannot be negative."))
            if rule.max_amount and rule.min_amount > rule.max_amount:
                raise ValidationError(self.env._("The minimum amount cannot exceed the maximum amount."))
            if rule.date_from and rule.date_to and rule.date_from > rule.date_to:
                raise ValidationError(self.env._("The validity end date is before its start date."))

    @api.model
    def _tnq_rules_for(self, company, department, month):
        """Active rules valid for the month and applicable to the department (an autonomous unit).

        A rule naming the department or one of its ancestors applies (``child_of`` semantics). Among rules
        sharing the same name only the most specific ones are kept: a rule naming the department itself
        beats one naming an ancestor, which beats a generic rule (no department).
        """
        month = fields.Date.to_date(month).replace(day=1)
        month_end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        department = department.sudo()
        chain = [int(part) for part in (department.parent_path or '').split('/') if part] or department.ids
        depth = {dept_id: index for index, dept_id in enumerate(chain)}
        domain = (
            Domain('company_id', '=', company.id)
            & (Domain('date_from', '=', False) | Domain('date_from', '<=', month_end))
            & (Domain('date_to', '=', False) | Domain('date_to', '>=', month))
            & (Domain('department_ids', '=', False) | Domain('department_ids', 'in', chain))
        )
        rules = self.sudo().search(domain)

        def specificity(rule):
            return max((depth[d] for d in rule.department_ids.ids if d in depth), default=-1)

        best = {}
        for rule in rules:
            best[rule.name] = max(best.get(rule.name, -1), specificity(rule))
        return rules.filtered(lambda r: specificity(r) == best[r.name])

    def _tnq_compute(self, dept_stats):
        """Monthly amount and basis label for one department.

        :param dept_stats: ``{'revenue_by_category': {cat_id: amount}, 'headcount': int,
            'headcount_by_grade': {grade_id: int}}``
        :return: ``(amount, basis_label)``; amount clamped to [min, max] and never below 0
        """
        self.ensure_one()
        if self.basis == 'percent':
            categories = self.category_ids or self.env['tnq.finance.revenue.category'].sudo().search(
                [('chargeable', '=', True)])
            revenue = dept_stats.get('revenue_by_category') or {}
            base = sum(revenue.get(cat.id, 0.0) for cat in categories)
            amount = base * self.rate / 100.0
            label = f"{_fmt(self.env, self.rate)}% × {_fmt(self.env, base)}"
        elif self.basis == 'per_head':
            headcount = dept_stats.get('headcount') or 0
            amount = headcount * self.rate
            label = f"{_fmt(self.env, headcount)} × {_fmt(self.env, self.rate)}"
        elif self.basis == 'per_level':
            by_grade = dept_stats.get('headcount_by_grade') or {}
            amount, parts = 0.0, []
            for line in self.level_line_ids:
                count = by_grade.get(line.grade_id.id, 0)
                if count:
                    amount += count * line.amount
                    parts.append(f"{line.grade_id.name} {_fmt(self.env, count)} × {_fmt(self.env, line.amount)}")
            label = ' + '.join(parts) or '0'
        else:
            amount = self.rate
            label = self.env._("Fixed")
        if self.max_amount and amount > self.max_amount:
            amount = self.max_amount
        amount = max(amount, self.min_amount or 0.0)
        return self.company_id.currency_id.round(amount), label


class OptFinanceChargeRuleLevel(models.Model):
    _name = 'tnq.finance.charge.rule.level'
    _description = 'Internal charge amount per cost grade'

    rule_id = fields.Many2one('tnq.finance.charge.rule', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(related='rule_id.currency_id')
    grade_id = fields.Many2one('tnq.finance.grade', required=True)
    amount = fields.Monetary(currency_field='currency_id')

    _rule_grade_uniq = models.Constraint('UNIQUE(rule_id, grade_id)', 'Each grade can appear once per charge rule.')
