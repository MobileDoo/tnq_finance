from odoo import api, fields, models
from odoo.exceptions import ValidationError


class OptFinanceGrade(models.Model):
    _name = 'tnq.finance.grade'
    _description = 'Cost grade'
    _order = 'sequence, name'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)


class OptFinanceCostRate(models.Model):
    """Standard (blended) hourly cost per job and/or grade, valid for a period.

    Direct labor and bench are valued with these rates, never with real salaries.
    Lookup for an employee at a date (most specific first): job + grade, grade only,
    job only, generic rate (neither job nor grade).
    """
    _name = 'tnq.finance.cost.rate'
    _description = 'Standard hourly cost rate'
    _order = 'date_from desc, job_id, grade_id, id'

    name = fields.Char(compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    job_id = fields.Many2one('hr.job', string='Job position')
    grade_id = fields.Many2one('tnq.finance.grade', string='Grade')
    date_from = fields.Date(required=True, default=lambda self: fields.Date.context_today(self).replace(month=1, day=1))
    date_to = fields.Date(help="Empty: open-ended.")
    hourly_cost = fields.Monetary(required=True, currency_field='currency_id')
    loaded_factor = fields.Float(string='Fully-loaded factor', default=1.0, digits=(6, 3),
                                 help="Multiplier for social charges, equipment, etc. 1.0 = no loading.")
    standard_cost = fields.Monetary(compute='_compute_standard_cost', currency_field='currency_id',
                                    string='Standard cost / hour')
    active = fields.Boolean(default=True)

    @api.depends('job_id', 'grade_id', 'date_from')
    def _compute_name(self):
        for rate in self:
            parts = [rate.job_id.name, rate.grade_id.name]
            label = ' / '.join(p for p in parts if p) or self.env._('Generic')
            rate.name = '%s (%s)' % (label, rate.date_from or '')

    @api.depends('hourly_cost', 'loaded_factor')
    def _compute_standard_cost(self):
        for rate in self:
            rate.standard_cost = rate.hourly_cost * (rate.loaded_factor or 1.0)

    @api.constrains('date_from', 'date_to', 'hourly_cost', 'loaded_factor')
    def _check_values(self):
        for rate in self:
            if rate.date_to and rate.date_to < rate.date_from:
                raise ValidationError(self.env._("The end date cannot be before the start date."))
            if rate.hourly_cost < 0 or rate.loaded_factor <= 0:
                raise ValidationError(self.env._("Rates must be positive."))

    @api.model
    def _tnq_rate_finder(self, company):
        """Return a function (employee, date) -> standard hourly cost (0.0 if none)."""
        rates = self.sudo().search([('company_id', '=', company.id)])
        cache = {}

        def find(employee, date):
            key = (employee.id, date)
            if key in cache:
                return cache[key]
            job = employee.sudo().job_id
            grade = employee.sudo().tnq_finance_grade_id
            valid = rates.filtered(lambda r: r.date_from <= date and (not r.date_to or r.date_to >= date))
            candidates = [
                valid.filtered(lambda r: job and grade and r.job_id == job and r.grade_id == grade),
                valid.filtered(lambda r: grade and not r.job_id and r.grade_id == grade),
                valid.filtered(lambda r: job and r.job_id == job and not r.grade_id),
                valid.filtered(lambda r: not r.job_id and not r.grade_id),
            ]
            value = 0.0
            for found in candidates:
                if found:
                    value = found.sorted('date_from', reverse=True)[0].standard_cost
                    break
            cache[key] = value
            return value

        return find
